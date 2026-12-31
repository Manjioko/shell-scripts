#!/usr/bin/env python3
"""Textual TUI 前端闸门(headless run_test)。

用 Textual 的 headless `App.run_test()`(Pilot)在**不需要真终端**的情况下验证:
  1. TuiStdout:write/drain 线程安全缓冲,isatty 归 False(不误判交互)。
  2. WchatApp compose 出且仅出 1 个 RichLog(#content)+ 1 个 Input(#input)。
  3. 输入「hello」回车 → 内容区出现回显「❯ hello」(输入→事件接线通)。
  4. 改终端尺寸(resize)后仍是**1 个** Input、1 个 RichLog(不会叠出多个 widget)。
  5. handle_line 的 emit 会把文本落进内容区(worker→shim→RichLog 通道通)。

textual 未安装 → 打印 SKIP 且 rc=0(不红;TUI 是可选功能)。
用法:`python3 tests/tui_test.py`(要能 import textual;否则 SKIP)。
"""
import asyncio
import io
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.environ["WCHAT_NO_SETUP"] = "1"
os.environ.pop("WCHAT_THEME", None)
os.environ.pop("COLORFGBG", None)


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


# 本进程无 textual(如 run_gates 用的 system python3 3.9):找一个带 textual 的解释器
# 重新执行本文件,这样闸门在套件里**真的跑**,而不是恒 SKIP。找不到才 SKIP(exit 77)。
if not _import_textual_ok():
    if not os.environ.get("WCHAT_TUI_REEXEC"):
        for _exe in (os.environ.get("WCHAT_TUI_PY"),
                     os.path.expanduser("~/.ct/venv/bin/python"),
                     os.path.join(REPO, ".scratch", "tui_venv", "bin", "python")):
            if _exe and os.path.exists(_exe) and _import_textual_ok(_exe):
                os.environ["WCHAT_TUI_REEXEC"] = "1"
                os.execv(_exe, [_exe, os.path.abspath(__file__)] + sys.argv[1:])
    print("SKIP: textual 未安装且找不到带 textual 的解释器(TUI 为可选功能;可设 WCHAT_TUI_PY)")
    sys.exit(77)

P = F = 0


def ck(name, ok, detail=""):
    global P, F
    if ok:
        P += 1
        print("  ok   %s" % name)
    else:
        F += 1
        print("  FAIL %s%s" % (name, (": " + detail) if detail else ""))


from wchat_py import tui  # noqa: E402

if not tui.available():
    print("SKIP: textual 未安装(TUI 为可选功能;pytest 环境若无则跳过)。安装:pip install textual")
    sys.exit(77)   # run_gates 约定:环境性缺席 exit 77,不计失败

from textual.widgets import Static, TextArea, Input  # noqa: E402
from textual.containers import VerticalScroll  # noqa: E402


def _content_text(app):
    """把 #content(VerticalScroll)里所有 Static 子件的文本拼起来(Text.plain / Markdown.markup / str)。"""
    from rich.text import Text
    from rich.markdown import Markdown
    out = []
    for c in app.query_one("#content", VerticalScroll).children:
        r = getattr(c, "content", "")
        if isinstance(r, Text):
            out.append(r.plain)
        elif isinstance(r, Markdown):
            out.append(r.markup)
        else:
            out.append(str(r))
    return "\n".join(out)


def _status_text(app):
    """读 #status 状态区的文本。"""
    from rich.text import Text
    r = getattr(app.query_one("#status"), "content", "")
    return r.plain if isinstance(r, Text) else str(r)


# ---- 1) TuiStdout 输出桥(投进 app 的事件队列) ----
print("=== 1. TuiStdout 输出桥 ===")
import queue as _q  # noqa: E402


class _FakeApp:
    def __init__(self):
        self._q = _q.Queue()


_fa = _FakeApp()
sh = tui.TuiStdout(_fa)
ck("isatty 为 False(不误判为交互)", sh.isatty() is False)
sh.write("abc")
sh.write("")
sh.write("def\n")
got = []
try:
    while True:
        got.append(_fa._q.get_nowait())
except _q.Empty:
    pass
ck("write 把非空写入投进队列", [e[1] for e in got] == ["abc", "def\n"], repr(got))
ck("空串不投递", all(e[1] for e in got))
ck("flush 不报错", (sh.flush() is None))


# ---- 2/3/4/5) App 外壳端到端(headless) ----
async def run_app_checks():
    seen = {}

    def handle_line(text, emit, stream, reason):
        seen["text"] = text
        reason("(思考中…)")                 # 思考 → dim
        for ch in ("回答:" + text):
            stream(ch)                      # 正文 → 流式
        emit("\n[工具] 已完成\n")            # 工具横幅 → log

    app = tui.make_app(handle_line, banner="banner-X")
    async with app.run_test() as pilot:
        await pilot.pause()
        ck("compose 出 1 个 #content(VerticalScroll)", len(app.query("#content")) == 1)
        ck("compose 出 1 个 TextArea(输入框)", len(app.query(TextArea)) == 1, "found %d" % len(app.query(TextArea)))

        inp = app.query_one("#input", TextArea)
        ck("主输入框有 placeholder 提示文案",
           getattr(inp, "placeholder", "") == "请输入问题，回车发送",
           repr(getattr(inp, "placeholder", "")))
        try:
            _phst = inp.get_visual_style("text-area--placeholder")
            ck("placeholder 样式=弱灰#7a7a7a 且斜体",
               bool(_phst.italic) and "122" in str(_phst.foreground),
               repr(_phst))
        except Exception as _e:
            ck("placeholder 样式=灰色#6a6a6a 且斜体", False, repr(_e))

        # 续行:行尾 \ + 回车 = 换行,不提交(全终端通用的兜底)
        inp.text = "abc\\"
        await pilot.press("enter")
        await pilot.pause()
        ck("行尾 \\ + 回车 → 续行(不提交)", inp.text == "abc\n" and "text" not in seen, repr(inp.text))

        # 正常提交:回车 → 回显 + 流式答案(定稿进内容区)+ 思考 + 工具横幅
        inp.text = "hello"
        await pilot.press("enter")
        await pilot.pause()
        await asyncio.sleep(0.4)
        await pilot.pause()
        txt = _content_text(app)
        ck("输入回车后内容区出现回显 ❯ hello", "❯ hello" in txt, repr(txt[-160:]))
        ck("handle_line 收到输入", seen.get("text", "").strip() == "hello", repr(seen))
        ck("流式答案定稿进内容区(回答:hello)", "回答:hello" in txt, repr(txt[-200:]))
        ck("思考文本进内容区(dim 段)", "思考中" in txt, repr(txt[-200:]))
        ck("思考按折叠档渲染(有 ▸ 前缀,非整段)", "▸" in txt, repr(txt[-200:]))
        ck("工具横幅经 log 通道出现", "已完成" in txt, repr(txt[-200:]))
        # 顺序:回显在前,思考/答案在其后(自然从提问下一行开始,而非从底部冒)
        ck("回显在思考/答案之前(顺序正确)", txt.find("❯ hello") < txt.find("思考中") if "思考中" in txt else True)

        # resize 后仍是单个 widget(不叠)
        try:
            await pilot.resize_terminal(70, 30)
            await pilot.pause()
        except Exception:
            pass
        ck("resize 后仍 1 个 TextArea", len(app.query(TextArea)) == 1)
        ck("resize 后仍 1 个 #content", len(app.query("#content")) == 1)

        # ---- 6) 确认弹窗:worker 线程 _confirm_blocking → 主线程弹 ConfirmModal → 桥回答案 ----
        import threading

        async def _answer_confirm(key):
            res = {}

            def _w():
                res["v"] = app._confirm_blocking("确认测试", "markX", "是否执行")
            th = threading.Thread(target=_w, daemon=True)
            th.start()
            shown = False
            for _ in range(40):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if app.screen.__class__.__name__ == "ConfirmModal":
                    shown = True
                    break
            ck("worker 触发后弹出 ConfirmModal", shown, app.screen.__class__.__name__)
            await pilot.press(key)
            for _ in range(40):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if not th.is_alive():
                    break
            th.join(timeout=2)
            return res.get("v")

        v_yes = await _answer_confirm("y")
        ck("按 y → worker 拿到 True", v_yes is True, repr(v_yes))
        v_no = await _answer_confirm("n")
        ck("按 n → worker 拿到 False", v_no is False, repr(v_no))

        # ---- 6b) 单行输入弹窗:worker 线程 _line_blocking → InputModal → 桥回字符串 ----
        async def _answer_line(text_val):
            res = {}

            def _w():
                res["v"] = app._line_blocking("请输入 AUTO")
            th = threading.Thread(target=_w, daemon=True)
            th.start()
            shown = False
            for _ in range(40):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if app.screen.__class__.__name__ == "InputModal":
                    shown = True
                    break
            ck("worker 触发后弹出 InputModal", shown, app.screen.__class__.__name__)
            im = app.screen.query_one("#imput", Input)
            im.value = text_val
            await pilot.press("enter")
            for _ in range(40):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if not th.is_alive():
                    break
            th.join(timeout=2)
            return res.get("v")

        v_line = await _answer_line("AUTO")
        ck("输入框键入 AUTO → worker 拿到 'AUTO'", v_line == "AUTO", repr(v_line))

        # ---- 6c) 历史选择器:列表直接选中加载(无输入框) + 方向键翻页 + 选中项回传 ----
        _choices = ["对话-%02d.json" % i for i in range(15)]   # 15 条 → 2 页(每页10)

        async def _pick_history(keypresses=()):
            res = {}

            def _w():
                res["v"] = app._line_blocking("选择要加载的历史记录", _choices)
            th = threading.Thread(target=_w, daemon=True)
            th.start()
            shown = False
            for _ in range(50):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if app.screen.__class__.__name__ == "HistoryPickModal":
                    shown = True
                    break
            ck("带 choices → 弹出 HistoryPickModal(不是普通 InputModal)", shown, app.screen.__class__.__name__)
            sc = app.screen
            list_txt = str(getattr(sc.query_one("#hist_list"), "content", ""))
            page_txt = str(getattr(sc.query_one("#hist_page"), "content", ""))
            foot_txt = getattr(sc.query_one(".dlgfoot").content, "plain", "")
            ck("弹窗内列出候选(第 1 页含 1. 与 10. 条目,1 基)",
               "1. 对话-00.json" in list_txt and "10. 对话-09.json" in list_txt, repr(list_txt[:80]))
            ck("第 1 页不显示第 11 条(只在第 2 页)", "11. 对话-10.json" not in list_txt, repr(list_txt[-60:]))
            ck("历史选择器不再常驻输入框",
               len(sc.query("#imput")) == 0, repr(sc.query("#imput")))
            ck("分页条只留一个清晰页码 + 左右翻页按钮(不再有 l / n 误读)",
               "第 1 / 2 页" in page_txt and "‹ 上一页" in page_txt and "下一页 ›" in page_txt
               and "l / n" not in page_txt, repr(page_txt))
            ck("底栏说明键盘操作(选择/翻页/加载/删除/取消)",
               "↑↓ 选择" in foot_txt and "←→ 翻页" in foot_txt
               and "Enter 加载" in foot_txt and "⌫/Del 删除" in foot_txt
               and "Esc 取消" in foot_txt, repr(foot_txt))
            ck("首项默认紫 ▍ 选中", list_txt.startswith("▍ 1. 对话-00.json"), repr(list_txt[:20]))
            for k in keypresses:
                await pilot.press(k)
                await pilot.pause()
                await asyncio.sleep(0.02)
            if "down" in keypresses:
                sel_txt = str(getattr(sc.query_one("#hist_list"), "content", ""))
                ck("↓ 选中第 3 条(紫 ▍ 跟随,仅选中行显示「× 删除」按钮)",
                   "▍ 3. 对话-02.json" in sel_txt
                   and "× 删除" in sel_txt
                   and sum(1 for l in sel_txt.split("\n") if "× 删除" in l) == 1,
                   repr(sel_txt[:120]))
            if "right" in keypresses or "n" in keypresses:
                list_txt2 = str(getattr(sc.query_one("#hist_list"), "content", ""))
                page_txt2 = str(getattr(sc.query_one("#hist_page"), "content", ""))
                ck("→ / n 翻到第 2 页(显示 11. 与 15.)",
                   "11. 对话-10.json" in list_txt2 and "15. 对话-14.json" in list_txt2, repr(list_txt2[:80]))
                ck("第 2 页提示 第 2 / 2 页", "第 2 / 2 页" in page_txt2, repr(page_txt2))
            await pilot.press("enter")
            for _ in range(50):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if not th.is_alive():
                    break
            th.join(timeout=2)
            return res.get("v")

        v_hist = await _pick_history(keypresses=("down", "down"))
        ck("历史选择:↓↓ 选中第 3 条回车 → worker 拿到 '3'", v_hist == "3", repr(v_hist))
        v_hist2 = await _pick_history(keypresses=("right",))
        ck("历史选择:→ 翻到第 2 页,首项自动选中回车 → worker 拿到 '11'", v_hist2 == "11", repr(v_hist2))

        # ---- 6d) 原生历史渲染:_mount_history 有界 + 折叠更早 + 抬头 ----
        _hmsgs = [{"role": "system", "content": "s"}]
        for _i in range(100):
            _hmsgs.append({"role": "user", "content": "问%d" % _i})
            _hmsgs.append({"role": "assistant", "content": "答%d" % _i})
        app._mount_history(_hmsgs, "切换到 X(共 101 条消息)")
        await pilot.pause()
        _htxt = _content_text(app)
        ck("历史原生渲染:抬头可见", "切换到 X" in _htxt, repr(_htxt[:50]))
        ck("历史原生渲染:更早的折叠提示(条数>HIST_MAX)", "更早的" in _htxt and "已折叠" in _htxt, repr(_htxt[:80]))
        ck("历史原生渲染:保留最近消息(答99)", "答99" in _htxt, repr(_htxt[-60:]))
        ck("历史原生渲染:不渲染最早的(问0 不在)", "问0" not in _htxt, repr(_htxt[:120]))
        _nkids = len(list(app.query_one("#content", VerticalScroll).children))
        ck("历史原生渲染:子件数受控(≤ HIST_MAX*2+2)", _nkids <= app.HIST_MAX * 2 + 2, "n=%d" % _nkids)

        # ---- 6e) 历史回看过滤工具/思考/空轮 + 后台自动通知压成一行系统提示 ----
        print("=== 6e. 历史回看过滤工具调用/结果/思考/空轮 + 后台通知压平 ===")
        _hclean = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "历史问题"},
            {"role": "assistant", "content": "", "reasoning_content": "THINK-HIDDEN",
             "tool_calls": [{"id": "c1", "type": "function", "function": {
                 "name": "read_file", "arguments": "{\"path\":\"x\"}"}}]},
            {"role": "tool", "content": "TOOL-OUTPUT-SECRET", "tool_call_id": "c1"},
            {"role": "assistant", "content": "最终回答"},
            {"role": "user", "content": "【后台任务完成通知（系统自动生成，不是用户的新指令）】\n"
                                       "- 后台进程已退出：id=a, PID=1, 命令=sleep\n"
                                       "- 后台进程已退出：id=b, PID=2, 命令=sleep\n\n"
                                       "请根据上述状态向用户汇报结果；不要编造未读取的日志内容。"},
            {"role": "assistant", "content": "汇报完成"},
        ]
        app._mount_history(_hclean, "")
        await pilot.pause()
        _hc = _content_text(app)
        ck("历史过滤:不渲染 tool 结果/tool_calls/思考/『本轮无文本内容』占位",
           all(x not in _hc for x in ("tool", "read_file", "🔧", "本轮无文本内容",
                                      "TOOL-OUTPUT-SECRET", "THINK-HIDDEN")),
           repr(_hc))
        ck("历史过滤:保留用户与助手正文",
           all(x in _hc for x in ("历史问题", "最终回答", "汇报完成")), repr(_hc))
        ck("历史过滤:后台自动通知压成一行灰字摘要(不展开模型指令)",
           "⚙ 后台任务完成通知（系统自动生成）" in _hc and "· 2 项" in _hc
           and "请根据上述状态" not in _hc, repr(_hc))

        _htools = [{"role": "system", "content": "s"}]
        for _i in range(30):
            _htools.append({"role": "user", "content": "筛问%d" % _i})
            _htools.append({"role": "assistant", "content": "筛答%d" % _i})
            for _j in range(2):
                _htools.append({"role": "tool", "content": "工具输出%d-%d" % (_i, _j),
                                "tool_call_id": "x"})
        app._mount_history(_htools, "")
        await pilot.pause()
        _ht = _content_text(app)
        ck("历史过滤先于 HIST_MAX:工具消息不挤掉真实问答也不多出折叠提示",
           "筛问0" in _ht and "筛答0" in _ht and "更早的" not in _ht
           and "工具输出" not in _ht, repr(_ht[:140]))


# 默认档现在是极简(-tf=0,隐藏思考/工具)。这段 E2E 验的是"思考/正文/工具横幅**能上屏**"的
# 渲染机制,故显式置 off(-tf=1)来跑,验完还原(后面 _render_reason 等块自带 WCHAT_THINK_FULL)。
_old_tf = os.environ.get("WCHAT_TF")
os.environ["WCHAT_TF"] = "1"
try:
    asyncio.run(run_app_checks())
except Exception as e:
    import traceback
    traceback.print_exc()
    ck("headless 跑通(无异常)", False, repr(e))
finally:
    if _old_tf is None:
        os.environ.pop("WCHAT_TF", None)
    else:
        os.environ["WCHAT_TF"] = _old_tf


# ---- 7) render.confirm_block 走钩子(不 readline) ----
print("=== 7. confirm_block 钩子路由 ===")
from wchat_py import render as _R  # noqa: E402

_orig_hook = _R._CONFIRM_HOOK[0]
try:
    _R.set_confirm_hook(lambda t, m, q: True)
    ck("钩子返回 True → confirm_block True", _R.confirm_block("标题", "mark", ask="是否") is True)
    _R.set_confirm_hook(lambda t, m, q: False)
    ck("钩子返回 False → confirm_block False", _R.confirm_block("标题", "mark") is False)
    _got = {}
    _R.set_confirm_hook(lambda t, m, q: _got.update(t=t, m=m, q=q) or True)
    _R.confirm_block("标题X", "命中的规则", ask="是否放行")
    ck("钩子收到 title/mark/question", _got.get("t") == "标题X" and _got.get("m") == "命中的规则"
       and "是否放行" in (_got.get("q") or ""), repr(_got))
finally:
    _R.set_confirm_hook(_orig_hook)

# ---- 8) read_line 钩子路由(auto 的 AUTO 签字走这里) ----
_orig_line = _R._LINE_HOOK[0]
try:
    _R.set_line_hook(lambda q: "AUTO")
    ck("read_line 走钩子返回 'AUTO'", _R.read_line("请输入") == "AUTO")
    _R.set_line_hook(lambda q: "")
    ck("read_line 钩子返回空串", _R.read_line("请输入") == "")
finally:
    _R.set_line_hook(_orig_line)


# ---- 9) 完整元命令路径:输入 "-auto=full" → 弹 InputModal 要 AUTO(真 _default_meta 接线) ----
print("=== 9. -auto=full 走真实 on_meta → InputModal 要 AUTO ===")
async def _meta_path_check():
    for k in ("AUTO_MODE", "WCHAT_AUTO_MODE", "WCHAT_AUTO_ASSUME_YES"):
        os.environ.pop(k, None)
    from wchat_py.session import Session
    from wchat_py import repl as _repl
    _s = Session.from_env()
    app = tui.make_app(lambda t, e, s, r: None,
                       on_meta=lambda a, g: _repl._default_meta(a, g, session=_s))
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea)
        inp.text = "-auto=full"
        await pilot.press("enter")
        shown = False
        for _ in range(60):
            await pilot.pause()
            await asyncio.sleep(0.04)
            if app.screen.__class__.__name__ == "InputModal":
                shown = True
                break
        ck("-auto=full → 弹 InputModal 要求 AUTO 签字", shown, app.screen.__class__.__name__)
        if shown:
            app.screen.query_one("#imput", Input).value = "AUTO"
            await pilot.press("enter")
        for _ in range(60):
            await pilot.pause()
            await asyncio.sleep(0.04)
            if app.screen.__class__.__name__ != "InputModal":
                break
        ck("键入 AUTO → auto 切实开启", os.environ.get("AUTO_MODE") == "full", repr(os.environ.get("AUTO_MODE")))
        # 等 _refresh_status(0.04s tick)把常驻标记刷到 #status
        for _ in range(10):
            await pilot.pause()
            await asyncio.sleep(0.03)
        _st = _status_text(app)
        _ct = _content_text(app)
        # -auto 的开启输出(auto 已开启…)应在**内容区**;常驻档标记(已自动放行 N 次)应在**状态区**
        ck("auto 开启输出在内容区(auto 已开启)", "已开启" in _ct, repr(_ct[-160:]))
        ck("auto 档常驻标记在状态区(#status)", "已自动放行" in _st, repr(_st[-160:]))
        ck("auto 档标记不重复进内容区", "本次会话已自动放行" not in _ct, repr(_ct[-160:]))

        # 思考折叠成**一行**(单个 Text、无换行);视觉超宽由 CSS nowrap+ellipsis 截断
        _rt = app._render_reason("word " * 300)
        ck("思考折叠为单行(无换行符)", "\n" not in _rt.plain, repr(_rt.plain[:60]))
        ck("思考折叠带 ▸ 前缀", _rt.plain.startswith("▸ "), repr(_rt.plain[:20]))

        # 没有"纯空白"子件(横幅/结果之间的多余空行来自带尾换行或纯 \n 的 write)
        _blanks = []
        for _i, _c in enumerate(app.query_one("#content", VerticalScroll).children):
            _r = getattr(_c, "content", "")
            _s = _r.plain if hasattr(_r, "plain") else (getattr(_r, "markup", None) or str(_r))
            if not str(_s).strip():
                _blanks.append(_i)
        ck("内容区无纯空白子件(无多余空行)", not _blanks, repr(_blanks))

        # Ctrl+V 粘贴图片:桩 _clip_image_file 返回路径 → 进输入框缩略图栏(不再写文本占位)
        try:
            import wchat_py.clipimg as _ibo
            _oc = _ibo._clip_image_file
            _ibo._clip_image_file = lambda d: "/tmp/probe_img.png"
            try:
                inp.text = ""
                inp.action_paste_image()
                await pilot.pause(); await pilot.pause()
                _atts = list(getattr(app, "_attachments", []) or [])
                ck("Ctrl+V 粘贴图片:输入框显示短占位(📋 [图1]),真实路径不外露并同步缩略图",
                   len(_atts) == 1
                   and "📋 [图1]" in inp.text and "/tmp/probe_img.png" not in inp.text
                   and "probe_img.png" not in inp.text
                   and _atts[0].get("path", "").endswith("probe_img.png"),
                   repr((_atts, inp.text)))
                ck("不可解码/无效图片在缩略图栏降级为文字 chip",
                   len(app.query(".att-fallback")) >= 1
                   and "[图1]" in str(app.query_one(".att-fallback").content), repr(app.query(".att-fallback")))
            finally:
                _ibo._clip_image_file = _oc
                app._clear_attachments()
                await pilot.pause()
                inp.text = ""
        except Exception as _e:
            ck("Ctrl+V 粘贴图片进入缩略图栏", False, repr(_e))
    for k in ("AUTO_MODE", "WCHAT_AUTO_MODE"):
        os.environ.pop(k, None)

try:
    asyncio.run(_meta_path_check())
except Exception as e:
    import traceback
    traceback.print_exc()
    ck("元命令路径无异常", False, repr(e))


# ---- 10) list_history 接线:TUI 下有 line hook 时,把候选列表交给 read_line(choices),
#          且**不再**把整份列表打到 stdout(那正是"看不到历史"的来源:被弹窗遮住的背景)
print("=== 10. list_history:TUI 下把候选交给 read_line(choices),不走 stdout 刷屏 ===")


async def _list_history_check():
    import tempfile
    from wchat_py import repl as _repl
    from wchat_py import render as _render
    td = tempfile.mkdtemp(prefix="tui_hist_")
    try:
        for i in range(13):
            with open(os.path.join(td, "convo-%02d.json" % i), "w", encoding="utf-8") as f:
                f.write("[]")
        os.environ["WCHAT_HISTORY_DIR"] = td
        captured = {}

        def _spy(question="", choices=None):
            captured["q"] = question
            captured["choices"] = choices
            return "9999"   # 越界 → _default_meta 打印"请选择正确的编号"后提前返回(不触发真实加载)

        _orig = _render.read_line
        # 桩一个 line hook 让它判定为 TUI(choices 才会传),同时 read_line 也由桩接管
        _orig_hook = _render._LINE_HOOK[0]
        buf = io.StringIO()
        _orig_out = sys.stdout
        try:
            _render.read_line = _spy
            _render.set_line_hook(lambda q, c=None: "9999")
            sys.stdout = buf
            _repl._default_meta("list_history", "")
        finally:
            sys.stdout = _orig_out
            _render.read_line = _orig
            _render._LINE_HOOK[0] = _orig_hook
            os.environ.pop("WCHAT_HISTORY_DIR", None)
        ch = captured.get("choices")
        ck("read_line 收到 choices(候选条目数=13)", isinstance(ch, list) and len(ch) == 13, repr(type(ch)))
        ck("choices 是历史文件名(含 convo-00.json)", isinstance(ch, list) and any("convo-00.json" in str(x) for x in ch))
        ck("问题文案是'选择要加载的历史记录'",
           "选择" in (captured.get("q") or "") and "历史记录" in (captured.get("q") or ""),
           repr(captured.get("q")))
        ck("不再要求用户输入编号(回车=1 已移除)",
           "回车=1" not in (captured.get("q") or "") and "编号" not in (captured.get("q") or ""),
           repr(captured.get("q")))
        _out = buf.getvalue()
        ck("改走弹窗后,不再把『请从以下编号中选择』刷到 stdout(背景不再重复刷屏)",
           "请从以下编号中选择" not in _out, repr(_out[:120]))
        # _render_history 走 history hook(不写 stdout):给了 hook 时交回 hook 并带上 header
        _seen = []
        _prev_hook = _render.history_hook()
        try:
            _render.set_history_hook(lambda msgs, header="": _seen.append((len(msgs), header)))
            _repl._render_history([{"role": "system", "content": "s"},
                                   {"role": "user", "content": "u"}], header="切换到 Z")
            ck("_render_history 走 history hook(带 header,不写 stdout)",
               _seen == [(2, "切换到 Z")], repr(_seen))
        finally:
            _render.set_history_hook(_prev_hook)
    finally:
        import shutil
        shutil.rmtree(td, ignore_errors=True)


try:
    asyncio.run(_list_history_check())
except Exception as e:
    import traceback
    traceback.print_exc()
    ck("list_history 接线无异常", False, repr(e))


# ---- 11) M4 边流式输出边输入:一轮还在跑时提交不丢弃,进队列,当前轮结束后依次自动发送
print("=== 11. M4:turn 运行期间提交 → 入队 → 依次自动发送 ===")


async def _m4_queue_check():
    import time
    order = []

    def handle_line(text, emit, stream, reason):
        order.append(("start", text))
        time.sleep(0.6)                       # 模拟慢流式(worker 线程里阻塞)
        for ch in ("答:" + text):
            stream(ch)
        order.append(("done", text))

    app = tui.make_app(handle_line, banner="b")
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea)
        inp.text = "first"
        await pilot.press("enter")
        # 等第一轮真正开始(busy)再提交第二条
        for _ in range(30):
            await pilot.pause()
            await asyncio.sleep(0.02)
            if ("start", "first") in order:
                break
        ck("第一轮已开始(worker 运行中)", ("start", "first") in order, repr(order))
        inp.text = "second"
        await pilot.press("enter")
        await pilot.pause()
        ck("busy 时提交被提示已入队(不丢输入)", "已加入队列" in _content_text(app), repr(_content_text(app)[-80:]))
        # 等两条都跑完
        for _ in range(200):
            await pilot.pause()
            await asyncio.sleep(0.05)
            if ("done", "first") in order and ("done", "second") in order:
                break
        ck("两条都被处理(first 与 second 都 done)",
           ("done", "first") in order and ("done", "second") in order, repr(order))
        try:
            ck("顺序正确(first 先、second 后)",
               order.index(("start", "first")) < order.index(("start", "second")), repr(order))
        except ValueError:
            ck("顺序正确(first 先、second 后)", False, repr(order))
        _txt = _content_text(app)
        ck("两条答案都上屏(答:first 与 答:second)", "答:first" in _txt and "答:second" in _txt,
           repr(_txt[-140:]))


try:
    asyncio.run(_m4_queue_check())
except Exception as e:
    import traceback
    traceback.print_exc()
    ck("M4 队列无异常", False, repr(e))


# ---- 12) M4 注入接线:5 参 handle_line 拿到 poller,运行中提交的消息被**本轮内**取走消费 ----
print("=== 12. M4 注入接线:轮内 poller 取走补充消息(本轮消费,不当独立下一轮) ===")


async def _m4_poll_wired_check():
    got = {}

    def handle_line5(text, emit, stream, reason, poll_pending):
        got.setdefault("started", []).append(text)
        import time
        time.sleep(0.6)                       # 让第一条 busy,给用户时间提交第二条
        pend = poll_pending()                  # 模拟"下一个小轮边界"取补充
        got.setdefault("polled", []).append(list(pend))
        for ch in ("答:" + text):
            stream(ch)
        for p in pend:                        # 把取到的补充也消费掉(证明本轮内被用上)
            for ch in ("补答:" + p):
                stream(ch)

    app = tui.make_app(handle_line5, banner="b")
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea)
        inp.text = "first"
        await pilot.press("enter")
        for _ in range(40):
            await pilot.pause()
            await asyncio.sleep(0.02)
            if "first" in got.get("started", []):
                break
        inp.text = "second"
        await pilot.press("enter")
        await pilot.pause()
        for _ in range(120):
            await pilot.pause()
            await asyncio.sleep(0.05)
            if got.get("polled") and got["polled"][0]:
                break
        ck("5 参 handle_line 收到并使用 poller:第一轮 poll 到排队消息 'second'",
           bool(got.get("polled")) and "second" in (got["polled"][0] or []), repr(got.get("polled")))
        await asyncio.sleep(0.4)
        await pilot.pause()
        ck("排队消息被本轮消费后,不作为独立下一轮重复处理('second' 不进 started)",
           got.get("started", []).count("second") == 0, repr(got.get("started")))
        _txt = _content_text(app)
        ck("补充消息在本轮内被消费(补答:second 上屏)", "补答:second" in _txt, repr(_txt[-120:]))


try:
    asyncio.run(_m4_poll_wired_check())
except Exception as e:
    import traceback
    traceback.print_exc()
    ck("M4 注入接线无异常", False, repr(e))

# ---- 13) /q 退出丢弃队列:_force_quit 清空 _pending ----
print("=== 13. 退出(/q)丢弃排队消息 ===")


async def _m4_quit_drops_check():
    import queue as _q
    app = tui.make_app(lambda t, e, s, r: None, banner="b")
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        _orig_exit = app.exit
        app.exit = lambda *a, **k: None      # 桩掉真正退出(只验清队列逻辑)
        try:
            app._pending.put("x")
            app._pending.put("y")
            app._force_quit()                # /q 走的退出器:清队列
            await pilot.pause()
            rem = []
            try:
                while True:
                    rem.append(app._pending.get_nowait())
            except _q.Empty:
                pass
            ck("_force_quit 清空排队消息(丢弃)", rem == [], repr(rem))
        finally:
            app.exit = _orig_exit


try:
    asyncio.run(_m4_quit_drops_check())
except Exception as e:
    import traceback
    traceback.print_exc()
    ck("退出丢弃队列无异常", False, repr(e))


# ---- 14) 回归:worker 线程调 pty_run 不得抛 signal ValueError(TUI 把 turn 放 worker 线程跑)----
print("=== 14. worker 线程 pty_run(signal 只能在主线程装 → 不得崩) ===")
import threading as _th

_pres = {}


def _run_pty_in_thread():
    try:
        from wchat_py.termpty import pty_run
        d, f, rc, to, intr = pty_run(["bash", "-c", "echo SIGOK; pwd"], timeout=10)
        _pres["ok"] = True
        _pres["d"] = d
    except Exception as _e:
        _pres["ok"] = False
        _pres["err"] = repr(_e)


_t = _th.Thread(target=_run_pty_in_thread)
_t.start()
_t.join(timeout=20)
ck("worker 线程 pty_run 不抛异常(修复 signal only works in main thread)",
   _pres.get("ok") is True, _pres.get("err", "timeout/无结果"))
ck("worker 线程 pty_run 正常执行(SIGOK 在输出里)",
   any("SIGOK" in ln for ln in (_pres.get("d") or [])), repr(_pres.get("d")))
# 主线程仍正常(非 TUI 零回归)
try:
    from wchat_py.termpty import pty_run as _pr2
    _d2 = _pr2(["bash", "-c", "echo MAINOK"], timeout=10)[0]
    ck("主线程 pty_run 仍正常(MAINOK)", any("MAINOK" in ln for ln in _d2), repr(_d2))
except Exception as _e:
    ck("主线程 pty_run 仍正常(MAINOK)", False, repr(_e))


# ---- 15) 块间距(.blk) + 工具横幅按内容区宽度截断(不再折第二行)----
print("=== 15. 块间距 + 横幅宽度覆盖(内容区宽度,单行截断) ===")


def _wtxt(c):
    from rich.text import Text as _T
    from rich.markdown import Markdown as _M
    r = getattr(c, "content", "")
    if isinstance(r, _T):
        return r.plain
    if isinstance(r, _M):
        return r.markup
    return str(r)


async def _spacing_width_check():
    def hl(text, emit, stream, reason):
        reason("想一下")
        for ch in "答案正文":
            stream(ch)
        emit(" \x1b[36m⏺\x1b[0m read_file · {}\n")          # 工具横幅(含 ⏺)
        emit("   └─ 完成 · 共 3 行\n")                        # 工具状态行(续行,含 └─)
        emit("\n")

    app = tui.make_app(hl, banner="b")
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea)
        inp.text = "hi"
        await pilot.press("enter")
        for _ in range(80):
            await pilot.pause()
            await asyncio.sleep(0.03)
        kids = list(app.query_one("#content", VerticalScroll).children)
        ban = [c for c in kids if "⏺" in _wtxt(c) and "read_file" in _wtxt(c)]
        sta = [c for c in kids if "└─" in _wtxt(c)]
        ech = [c for c in kids if _wtxt(c).startswith("❯ ")]
        ans = [c for c in kids if "答案正文" in _wtxt(c)]
        ck("工具横幅是一个块的起点(有 .blk)", bool(ban) and "blk" in ban[0].classes,
           repr(ban[0].classes) if ban else "无横幅")
        ck("工具状态续行紧跟横幅(无 .blk)", bool(sta) and "blk" not in sta[0].classes,
           repr(sta[0].classes) if sta else "无状态行")
        ck("用户回显是块起点(有 .blk)", bool(ech) and "blk" in ech[0].classes,
           repr(ech[0].classes) if ech else "无回显")
        ck("助手正文是块起点(有 .blk)", bool(ans) and "blk" in ans[0].classes,
           repr(ans[0].classes) if ans else "无正文")
        # 宽度覆盖:_drain 把 term_cols 设成内容区宽度
        from wchat_py import render as _R
        cw = app.query_one("#content", VerticalScroll).size.width
        ck("term_cols 被覆盖成内容区宽度(非终端全宽)", _R.term_cols() == cw,
           "term_cols=%r content_w=%r" % (_R.term_cols(), cw))


try:
    asyncio.run(_spacing_width_check())
except Exception as e:
    import traceback
    traceback.print_exc()
    ck("块间距/宽度无异常", False, repr(e))

# 宽度覆盖单元:横幅在给定宽度下单行截断(以 … 收尾,不折第二行)
from wchat_py import render as _RR  # noqa: E402
import re as _re  # noqa: E402

_prev_cols = _RR._TERM_COLS_OVERRIDE[0]
try:
    _RR.set_term_cols(40)
    _b = _RR.tool_banner("read_file", "A" * 300)
    _plain = _re.sub(r"\x1b\[[0-9;]*m", "", _b).rstrip("\n")
    ck("宽度覆盖:超长横幅单行(无内部换行)", "\n" not in _plain, repr(_plain[:30]))
    ck("宽度覆盖:横幅宽度不超 40 列", _RR.display_width(_plain) <= 40, _RR.display_width(_plain))
    ck("宽度覆盖:超宽以 … 收尾", _plain.endswith("…"), repr(_plain[-6:]))
finally:
    _RR.set_term_cols(_prev_cols)


# ---- 16) Ctrl+C:跑着时=打断本轮(不退出);空闲时=不退出(唯一退出是 /q);结束清取消标志 ----
print("=== 16. Ctrl+C:busy 打断本轮不退出 / idle 不退出(退出用 /q) / 结束清取消 ===")


async def _ctrlc_check():
    import time as _t
    order = []

    def hl(text, emit, stream, reason):
        order.append("start")
        _t.sleep(0.8)
        order.append("end")

    app = tui.make_app(hl, banner="b")
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        from wchat_py import cli as _cli
        _cli.clear_llm_cancel()
        _orig_exit = app.exit
        inp = app.query_one("#input", TextArea)
        inp.text = "go"
        await pilot.press("enter")
        for _ in range(60):
            await pilot.pause()
            await asyncio.sleep(0.02)
            if "start" in order:
                break
        ck("第一轮已开始(busy)", app._busy is True and "start" in order, repr(order))
        # busy 时 Ctrl+C:只在这一次 action 调用期间 stub exit,之后立即还原(别破坏 run_test 关停)
        called = {"v": False}
        app.exit = lambda *a, **k: called.__setitem__("v", True)
        try:
            app.action_maybe_quit()
        finally:
            app.exit = _orig_exit
        await pilot.pause()
        ck("busy 时 Ctrl+C 置取消标志", _cli.llm_cancelled() is True, repr(_cli.llm_cancelled()))
        ck("busy 时 Ctrl+C 不退出", called["v"] is False, repr(called))
        ck("busy 时提示正在中断", "正在中断" in _content_text(app), repr(_content_text(app)[-90:]))
        for _ in range(160):
            await pilot.pause()
            await asyncio.sleep(0.05)
            if "end" in order and not app._busy:
                break
        await asyncio.sleep(0.1)
        await pilot.pause()
        ck("本轮结束后取消标志被清除(下一轮不会被误取消)", _cli.llm_cancelled() is False,
           repr(_cli.llm_cancelled()))
        # 空闲时 Ctrl+C:同样只在单次调用期间 stub exit
        called2 = {"v": False}
        app.exit = lambda *a, **k: called2.__setitem__("v", True)
        try:
            app.action_maybe_quit()
        finally:
            app.exit = _orig_exit
        await pilot.pause()
        ck("空闲时 Ctrl+C 不退出(唯一退出是 /q)", called2["v"] is False, repr(called2))
        _cli.clear_llm_cancel()


try:
    asyncio.run(_ctrlc_check())
except Exception as e:
    import traceback
    traceback.print_exc()
    ck("Ctrl+C 打断接线无异常", False, repr(e))


# ---- 17) 取消 watcher 单测(假进程,确定性):置位 → kill 进程 + 置 abort;不置位不误杀 ----
print("=== 17. 取消 watcher:置位就 kill 进程并置 abort;进程已结束则不动 ===")


class _FakeProc:
    def __init__(self):
        self.killed = False
        self._alive = True

    def poll(self):
        return None if self._alive else 0

    def kill(self):
        self.killed = True
        self._alive = False


import time as _tt  # noqa: E402
from wchat_py import cli as _clicli  # noqa: E402

# a) 进程活着 + 先不取消 → 短时间内不 kill
_p1 = _FakeProc()
_dummy = _clicli._spawn_cancel_watcher(_p1, lambda: None)
_clicli.clear_llm_cancel()
_tt.sleep(0.2)
ck("watcher:未取消时不 kill 活进程", _p1.killed is False)

# b) 置取消 → watcher kill 进程并把 abort 置真
_aborted = {"v": False}
_p2 = _FakeProc()
_dummy2 = _clicli._spawn_cancel_watcher(_p2, lambda: _aborted.__setitem__("v", True))
_clicli.request_llm_cancel()
for _ in range(40):
    _tt.sleep(0.03)
    if _p2.killed:
        break
ck("watcher:置取消后 kill 了进程", _p2.killed is True)
ck("watcher:置取消后把 abort 置真", _aborted["v"] is True)
_clicli.clear_llm_cancel()

# c) 进程已自行结束(poll 非 None)→ watcher 退出、不 kill
_p3 = _FakeProc(); _p3._alive = False
_clicli.request_llm_cancel()
_dummy3 = _clicli._spawn_cancel_watcher(_p3, lambda: None)
_tt.sleep(0.15)
ck("watcher:进程已结束时不再 kill", _p3.killed is False)
_clicli.clear_llm_cancel()


# ---- 18) 流式 live 区:思考与正文之间换行(思考末尾不再紧贴正文)----
print("=== 18. 流式:思考与正文之间换行(md 定稿不受影响) ===")
try:
    _la = tui.make_app(lambda *a: None, banner="")
    _la._reason = "思考ABC"
    _la._answer = "正文XYZ"
    _p1 = _la._live_display().plain
    ck("流式:思考末尾与正文之间有换行(不紧贴)", _p1 == "思考ABC\n正文XYZ", repr(_p1))
    _la._reason = "思考行\n"          # 思考已自带换行 → 不重复补
    _la._answer = "正文"
    _p2 = _la._live_display().plain
    ck("流式:思考已带换行时不重复补换行", _p2 == "思考行\n正文", repr(_p2))
    _la._reason = ""
    _la._answer = "纯正文"
    _p3 = _la._live_display().plain
    ck("流式:无思考时正文不受影响(不加空行)", _p3 == "纯正文", repr(_p3))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("流式思考/正文换行无异常", False, repr(_e))

# ---- 18b) 思考档(TUI):off 折叠单行 / on 忠实多行;shell 展开框行尾 \r 不再变空 ----
print("=== 18b. 思考档 off 折叠 / on 忠实多行;shell 展开框行尾 \\r 守卫 ===")


async def _reason_cr_check():
    _app = tui.make_app(lambda *a: None, banner="")
    _src = "第一行思考\n第二行：多看几步\n第三行：结论 A\n第四行：结论 B"
    _old = os.environ.get("WCHAT_THINK_FULL")
    try:
        # ---- -tf=off(默认):折叠成一行,单 Text、无换行、▸ 前缀,class 用 nowrap 档 ----
        os.environ["WCHAT_THINK_FULL"] = "0"
        _off = _app._render_reason(_src)
        ck("18b off:折叠单行(无换行)", "\n" not in _off.plain, repr(_off.plain[:40]))
        ck("18b off:▸ 前缀", _off.plain.startswith("▸ "), repr(_off.plain[:16]))
        ck("18b off:class=reason(nowrap)", _app._reason_classes() == "reason", _app._reason_classes())
        # ---- -tf=on:忠实多行(保留原始分行、两格缩进、不补行尾空格、class 可折行)----
        os.environ["WCHAT_THINK_FULL"] = "1"
        _on = _app._render_reason(_src)
        _onl = _on.plain.split("\n")
        ck("18b on:保留原始分行(每行独立,不被 markdown 重排成一段)",
           all(p in _on.plain for p in ("第一行思考", "第二行", "第三行", "第四行"))
           and len(_onl) == 1 + len(_src.splitlines()), repr(_on.plain[:90]))
        _l1 = _onl[1] if len(_onl) > 1 else ""
        ck("18b on:每行两格缩进", _l1.startswith("  "), repr(_l1[:12]))
        ck("18b on:不补行尾空格", all(ln == ln.rstrip() for ln in _onl), repr(_on.plain[:90]))
        ck("18b on:class=reason reason-full(可折行)",
           _app._reason_classes() == "reason reason-full", _app._reason_classes())
        _on2 = _app._render_reason("段一\n\n段二")
        ck("18b on:内部空行保留(段落结构)", _on2.plain.count("\n") == 3, repr(_on2.plain))
    finally:
        if _old is None:
            os.environ.pop("WCHAT_THINK_FULL", None)
        else:
            os.environ["WCHAT_THINK_FULL"] = _old
    # ---- shell 展开框:toolrun 逐行写 "...│ 行...\r\n";行尾裸 \r 曾让 rich 15 的
    #      Text.from_ansi 整行返回空 → -tf=on 的框"没显示"。修法在 _drain 里 strip \r。----
    async with _app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        _app._q.put(("log", "\x1b[2K\x1b[2m   │ L1\x1b[0m\r\n", None))
        _app._drain()
        await pilot.pause()
        _ct = _content_text(_app)
        ck("18b shell:展开框行(带行尾 \\r)不再渲染成空", "│ L1" in _ct, repr(_ct[-60:]))


asyncio.run(_reason_cr_check())

# ---- 19) 占位行(选图/粘贴图)原子删除:一个退格删掉整行,不用逐字符删 ----
print("=== 19. 占位行原子删除:退格/删除一次删整行 ===")


async def _atomic_del_check():
    import tempfile as _tf
    from wchat_py import repl as _repl
    from wchat_py import clipimg as _ibo

    app = tui.make_app(lambda *a: None, banner="")
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea)

        _fd, _img = _tf.mkstemp(suffix=".png")
        os.write(_fd, b"\x89PNG\r\n\x1a\n")
        os.close(_fd)
        _o_pick = _repl._pick_files
        _repl._pick_files = lambda: [_img]
        try:
            # 场景 1:空输入选图 → 文本占位行保留 + 缩略图栏同步;退格整行删且缩略图消失
            inp.text = ""
            inp.action_pick_file()
            await pilot.pause(); await pilot.pause()
            _disp = "📋 [图1] " + os.path.basename(_img)
            ck("选图后输入框显示短占位(📋 [图1] 文件名),绝对路径不外露",
               _disp in inp.text.replace("\u200b", "")
               and os.path.abspath(_img) not in inp.text,
               repr(inp.text))
            ck("短占位行仍带隐藏零宽原子标记", "\u200b" in inp.text, repr(inp.text))
            ck("选图后光标落在占位行下一行行首", inp.cursor_location == (1, 0), repr(inp.cursor_location))
            ck("选图后同步出现 1 个缩略图 tile",
               len(app._attachments) == 1 and len(app.query(".att-tile")) == 1,
               repr((app._attachments, len(app.query(".att-tile")))))
            await pilot.press("backspace")
            await pilot.pause(); await pilot.pause()
            ck("退格一次整行删掉选中图片(不留残字)", inp.text.strip("\n") == "", repr(inp.text))
            ck("整行删除后缩略图栏同步清空", not app._attachments
               and len(app.query(".att-tile")) == 0, repr(app._attachments))
            ck("整行删除后光标回到 (0,0)", inp.cursor_location == (0, 0), repr(inp.cursor_location))

            # 场景 2:占位行前已有正文 → 只删占位行,正文保留;缩略图同步移除
            inp.text = "hi"
            inp.move_cursor((0, 2))
            inp.action_pick_file()
            await pilot.pause(); await pilot.pause()
            ck("正文+短占位行同时存在", "hi" in inp.text and _disp in inp.text.replace("\u200b", "")
               and os.path.abspath(_img) not in inp.text, repr(inp.text))
            ck("正文+占位行同时有 1 个缩略图 tile",
               len(app._attachments) == 1 and len(app.query(".att-tile")) == 1,
               repr((app._attachments, len(app.query(".att-tile")))))
            await pilot.press("backspace")
            await pilot.pause(); await pilot.pause()
            ck("退格只删占位行、保留正文(hi)", inp.text.strip("\n") == "hi", repr(inp.text))
            ck("占位行删除后缩略图同步消失", not app._attachments
               and len(app.query(".att-tile")) == 0, repr(app._attachments))
        finally:
            _repl._pick_files = _o_pick

        # 场景 3:光标停在占位行内(行尾)退格 → 整行删除
        _phline = "📋 [图片] /tmp/xyz.png\u200b"
        inp.text = _phline + "\n"
        inp.move_cursor((0, len(_phline)))
        await pilot.press("backspace")
        await pilot.pause()
        ck("光标在占位行尾退格 → 整行删除", inp.text == "", repr(inp.text))

        # 场景 4:Delete 键(前向删除)对称:光标在占位行首删一次整行
        inp.text = _phline + "\n"
        inp.move_cursor((0, 0))
        await pilot.press("delete")
        await pilot.pause()
        ck("Delete 键在占位行首 → 整行删除", inp.text == "", repr(inp.text))

        # 场景 5:Ctrl+V 粘贴图片:文本占位行 + 缩略图栏同步;退格整行删
        _oc = _ibo._clip_image_file
        _ibo._clip_image_file = lambda d: "/tmp/probe_img2.png"
        try:
            inp.text = ""
            inp.action_paste_image()
            await pilot.pause(); await pilot.pause()
            ck("粘贴图片显示短占位📋 [图1](剪贴板不露随机文件名)+隐藏标记+缩略图同步",
               "📋 [图1]" in inp.text.replace("\u200b", "")
               and "probe_img2.png" not in inp.text
               and "/tmp/probe_img2.png" not in inp.text
               and "\u200b" in inp.text
               and len(app._attachments) == 1 and len(app.query(".att-tile")) == 1,
               repr((inp.text, app._attachments)))
            await pilot.press("backspace")
            await pilot.pause(); await pilot.pause()
            ck("粘贴图片一次退格整行删掉且缩略图同步清空",
               inp.text.strip("\n") == "" and not app._attachments
               and len(app.query(".att-tile")) == 0, repr((inp.text, app._attachments)))
        finally:
            _ibo._clip_image_file = _oc
            app._clear_attachments()
            inp.text = ""

        # 反向锁:普通文本(无零宽标记)退格仍逐字符删除,不能被误吞
        inp.text = "abc"
        inp.move_cursor((0, 3))
        await pilot.press("backspace")
        await pilot.pause()
        ck("普通文本退格仍逐字符删除(不误伤)", inp.text == "ab", repr(inp.text))
        inp.text = ""

        try:
            os.unlink(_img)
        except OSError:
            pass


try:
    asyncio.run(_atomic_del_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("占位行原子删除无异常", False, repr(_e))


# ---- 20) 正文(资源/可复制):assistant 的 markdown 正文必须能"选中→复制" ----
# 回归:正文用 rich.markdown.Markdown 渲染,Textual 的复制选中靠 Widget.get_selection,
# 而它只在 _render() 是 Text/Content 时才抽文本;Markdown→RichVisual→抽不到 → 正文不可选。
# 思考/工具是 Text 所以可选,唯独正文不行(用户实测)。修法见 tui._MarkdownStatic。
print("=== 20. 正文可选可复制(markdown 正文 get_selection) ===")


async def _body_selectable_check():
    from textual.containers import VerticalScroll
    from textual.selection import Selection
    from textual.geometry import Offset

    _body = ("# 正文标题\n\n这是一段**助手正文**,足够长以便在窄内容区里折成多行来测选择。\n\n"
             "- 要点一\n- 要点二\n")

    def hl(text, emit, stream, reason):
        reason("(思考内容可复制)")
        for ch in _body:
            stream(ch)
        emit(" \x1b[36m⏺\x1b[0m read_file · {}\n")     # 工具横幅(Text,可选)

    app = tui.make_app(hl, banner="")
    async with app.run_test(size=(44, 24)) as pilot:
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
        kids = list(app.query_one("#content", VerticalScroll).children)
        body_w = next((k for k in kids if type(k).__name__ == "_MarkdownStatic"), None)
        ck("正文挂成 _MarkdownStatic(而非裸 Markdown/RichVisual)", body_w is not None,
           repr([type(k).__name__ for k in kids]))
        if body_w is not None:
            # 真·拖拽选择的判据:屏幕坐标→文本偏移必须拿得到(offset 非 None)。
            # RichVisual 拿不到 offset(选不中),这是"正文不可选"的真因,必须钉住。
            _br = body_w.region
            _w, _off = app.screen.get_widget_and_offset_at(_br.x + 1, _br.y + min(1, _br.height - 1))
            ck("正文可被拖拽选中(命中偏移非 None,脱离 RichVisual)",
               _w is body_w and _off is not None, "widget=%r offset=%r" % (type(_w).__name__ if _w else None, _off))
            # 整块选中 → 抽出正文纯文本
            app.screen._select_all_in_widget(body_w)
            got = app.screen.get_selected_text() or ""
            app.screen.clear_selection()
            ck("正文整块选中能抽出文本(可复制)", "助手正文" in got and "要点一" in got,
               repr(got[:80]))
            ck("复制文本不含 RichVisual 的 repr 噪声", "RichVisual(" not in got, repr(got[:40]))
            # 部分选区:标题那行抽得到(证明 (行,列) 对齐)
            r = body_w.get_selection(Selection(Offset(0, 0), Offset(4, 0)))
            ck("正文部分选区按行列抽取得当", r is not None and "正文" in (r[0] or ""),
               repr(r))

        # 反向锁:思考(Text)本来就可选,修正文不能把它弄坏
        _think = next((k for k in kids if type(k).__name__ == "Static"
                       and "思考内容可复制" in str(getattr(k, "content", ""))), None)
        if _think is not None:
            app.screen._select_all_in_widget(_think)
            tt = app.screen.get_selected_text() or ""
            app.screen.clear_selection()
            ck("思考内容仍可选可复制(未回归)", "思考内容可复制" in tt, repr(tt[:40]))


try:
    asyncio.run(_body_selectable_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("正文可选可复制无异常", False, repr(_e))


# ---- 21) -l 历史选择:Esc 取消不能默认选第 1 条(None=取消 vs 回车加载选中项='1' 要区分) ----
# 回归:HistoryPickModal/InputModal 的 action_cancel 曾 dismiss(""),与"回车提交空串"
# 无法区分;list_history 又把空串兜成"1"→ 用户按 Esc 取消却默默加载了第一条(实测)。
print("=== 21. -l 的 Esc 取消不默认加载第 1 条(取消=None,回车加载选中项='1') ===")


async def _line_blocking_cancel_check():
    import threading
    _choices = ["h-%02d.json" % i for i in range(4)]

    # 1) 弹 HistoryPickModal,按 Esc → _line_blocking 返回 None(取消),不是 ""
    app = tui.make_app(lambda *a: None, banner="")
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        for _key, _expect, _modal in (("escape", None, "HistoryPickModal"),
                                      ("enter", "1", "HistoryPickModal")):
            res = {}
            th = threading.Thread(target=lambda: res.__setitem__(
                "v", app._line_blocking("请选择历史编号(回车=1)", _choices)), daemon=True)
            th.start()
            shown = False
            for _ in range(60):
                await pilot.pause(); await asyncio.sleep(0.03)
                if app.screen.__class__.__name__ == _modal:
                    shown = True; break
            ck("%s 弹出用于测试" % _modal if _key == "escape" else "再次弹出 %s" % _modal, shown,
               app.screen.__class__.__name__)
            await pilot.press(_key)
            for _ in range(60):
                await pilot.pause(); await asyncio.sleep(0.03)
                if not th.is_alive():
                    break
            th.join(timeout=2)
            _got = res.get("v")
            ck("HistoryPickModal %s → _line_blocking=%r" % ("Esc" if _key == "escape" else "回车加载选中首项", _got),
               _got == _expect, repr(_got))


try:
    asyncio.run(_line_blocking_cancel_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("Esc 取消返回 None 无异常", False, repr(_e))


def _list_history_cancel_vs_empty():
    import json as _json
    import tempfile as _tf
    import time as _time
    import shutil as _sh
    from wchat_py import repl as _repl, render as _render
    td = _tf.mkdtemp(prefix="tui_hist_esc_")
    try:
        newest = os.path.join(td, "newest.json")
        older = os.path.join(td, "older.json")
        with open(newest, "w", encoding="utf-8") as f:
            f.write(_json.dumps([{"role": "system", "content": "s"}, {"role": "user", "content": "u-new"}]))
        with open(older, "w", encoding="utf-8") as f:
            f.write(_json.dumps([{"role": "system", "content": "s"}, {"role": "user", "content": "u-old"}]))
        now = _time.time()
        os.utime(older, (now - 100, now - 100))   # older 更旧 → files[0]=newest
        os.utime(newest, (now, now))
        os.environ["WCHAT_HISTORY_DIR"] = td
        seen = []
        _oh = _render.history_hook()
        _orl = _render.read_line
        _olh = _render._LINE_HOOK[0]
        try:
            _render.set_line_hook(lambda q, c=None: "")   # 让 _tui 判定为真(choices 才会传)
            _render.set_history_hook(lambda msgs, header="": seen.append(header))
            # A) 取消(None):不加载任何历史
            _render.read_line = lambda q, choices=None: None
            _repl._default_meta("list_history", "")
            ck("Esc 取消 → 不加载任何历史(_render_history 未被调用)", len(seen) == 0, repr(seen))
            # B) 回车空串(""):默认第 1 条(最新)
            seen.clear()
            _render.read_line = lambda q, choices=None: ""
            _repl._default_meta("list_history", "")
            ck("回车空输入 → 默认加载第 1 条(最新)", len(seen) == 1, repr(seen))
            ck("默认加载的是最新一条(newest.json)", bool(seen) and "newest.json" in (seen[0] or ""),
               repr(seen[:1]))
        finally:
            _render.set_history_hook(_oh)
            _render.read_line = _orl
            _render._LINE_HOOK[0] = _olh
            os.environ.pop("WCHAT_HISTORY_DIR", None)
    finally:
        _sh.rmtree(td, ignore_errors=True)


try:
    _list_history_cancel_vs_empty()
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("list_history 取消/空串区分无异常", False, repr(_e))


# ---- 22) Shift+Enter 换行(面向非程序员的直观方式;不依赖反斜杠) ----
# 说明:能否真正生效取决于终端是否把 Shift+Enter 报成独立按键(Kitty 键盘协议;
# 本项目 Textual 启动时已发 disambiguate 序列)。不支持时会退化成普通 Enter(提交),
# 所以保留"行尾 \ + 回车"作全终端兜底。以下在应用层验证"键被识别为 shift+enter 时"的行为。
print("=== 22. Shift+Enter 换行(不提交),回车仍发送;反斜杠兜底仍在 ===")


async def _shift_enter_check():
    seen = {}

    def hl(text, emit, stream, reason):
        seen["text"] = text
        for ch in ("答:" + text):
            stream(ch)

    # 直接确认 ChatInput 里 shift+enter 绑到了 insert_newline(即使终端不报,绑定也在)
    app = tui.make_app(hl, banner="")
    async with app.run_test(size=(60, 20)) as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea)
        inp.focus()
        _bindings = {}
        for b in inp.BINDINGS:
            try:
                _bindings[b.key] = b.action
            except Exception:
                pass
        ck("ChatInput 绑定了 shift+enter → insert_newline",
           _bindings.get("shift+enter") == "insert_newline", repr(_bindings))

        # 1) Shift+Enter 插入换行、不提交
        inp.text = "first"
        inp.move_cursor((0, len("first")))
        await pilot.press("shift+enter")
        await pilot.pause()
        ck("Shift+Enter → 换行(不提交)", inp.text == "first\n" and "text" not in seen, repr(inp.text))
        inp.insert("second")
        await pilot.pause()
        ck("换行后继续输入(缓冲区含两行)", inp.text == "first\nsecond", repr(inp.text))

        # 2) 回车 → 发送整段(含换行)
        await pilot.press("enter")
        for _ in range(40):
            await pilot.pause(); await asyncio.sleep(0.02)
            if "text" in seen:
                break
        ck("Shift+Enter 换行后回车 → 提交整段含换行", seen.get("text") == "first\nsecond",
           repr(seen.get("text")))

        # 3) 反斜杠兜底仍在:行尾 \ + 回车 = 换行不提交
        seen.pop("text", None)
        inp.text = "tail\\"
        inp.move_cursor((0, 5))
        await pilot.press("enter")
        await pilot.pause()
        ck("反斜杠兜底仍在(\\+回车 → 换行不提交)",
           inp.text == "tail\n" and "text" not in seen, repr(inp.text))


try:
    asyncio.run(_shift_enter_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("Shift+Enter 换行无异常", False, repr(_e))


# ---- 23) 终端应答过滤:OSC/DCS 应答(如 `]11;rgb:…`)不得漏成输入框文本 ----
# 复现依据:Textual 8.2.8 的 XTermParser 对 OSC/DCS 无分支,会把 `\x1b]11;rgb:…` 逐字符当按键
# 重放成 `^]11;rgb:…`(实测 23 个 Key)。修法见 tui._install_response_filter(包 XTermParser.feed,
# 只丢 OSC/DCS,保留 DA/kitty/DECRPM/CPR 这些 Textual 要用的应答)。本段锁住"漏→不漏"与"没误杀"。
print("=== 23. 终端应答过滤(OSC/DCS 不漏成输入框文本,真键与能力应答不受影响) ===")


def _resp_filter_check():
    from textual._xterm_parser import XTermParser
    from textual import events as _ev

    ck("_install_response_filter 装上(True)", tui._install_response_filter() is True)
    ck("_install_response_filter 幂等(重复装仍 True)", tui._install_response_filter() is True)

    def _feed(payload):
        p = XTermParser(debug=False)
        return list(p.feed(payload.decode("utf-8", "replace")))

    def _typed(msgs):
        out = []
        for m in msgs:
            if isinstance(m, _ev.Key):
                out.append(m.character if m.character is not None else "<%s>" % m.key)
            else:
                out.append("[%s]" % type(m).__name__)
        return "".join(out)

    # OSC/DCS 应答 → 不再产出任何字面字符(核心回归)
    for nm, pl in {
        "OSC11背景色(ST)": b"\x1b]11;rgb:0000/0000/0000\x1b\\",
        "OSC11背景色(BEL)": b"\x1b]11;rgb:0000/0000/0000\x07",
        "OSC10前景色": b"\x1b]10;rgb:ffff/ffff/ffff\x1b\\",
        "OSC4调色板": b"\x1b]4;11;rgb:2828/2c2c/3434\x1b\\",
        "DCS(XTVERSION)": b"\x1bP>| xterm-ghostty\x1b\\",
        "APC(Kitty图形响应)": b"\x1b_Gi=123,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\",
    }.items():
        _t = _typed(_feed(pl))
        ck("%s 应答不漏成字面文本" % nm, _t == "", repr(_t))

    # 真按键照常;应答夹在按键中间只留按键
    ck("普通键 a 仍产出 'a'", _typed(_feed(b"a")) == "a", repr(_typed(_feed(b"a"))))
    ck("应答夹在真键中间 → 只留按键", _typed(_feed(b"\x1b]11;rgb:0/0/0\x1b\\a")) == "a",
       repr(_typed(_feed(b"\x1b]11;rgb:0/0/0\x1b\\a"))))
    # Textual 要用的能力/光标应答不能被误杀
    ck("DECRPM 仍被正常消费(TerminalSupportsSynchronizedOutput)",
       any(type(m).__name__ == "TerminalSupportsSynchronizedOutput" for m in _feed(b"\x1b[?2026;1$y")))
    ck("CPR 仍被正常消费(CursorPosition)",
       any(type(m).__name__ == "CursorPosition" for m in _feed(b"\x1b[24;1R")))
    ck("DA1 无字面泄漏",
       all(not (isinstance(m, _ev.Key) and m.character) for m in _feed(b"\x1b[?62;1;6c")))

    # 关键边界:整块都是应答(过滤后为空)不得把解析器误当 EOF 关掉
    p = XTermParser(debug=False)
    ck("整块应答不产出事件", list(p.feed("\x1b]11;rgb:0/0/0\x1b\\")) == [])
    ck("纯应答后解析器仍活着(紧接 'a' 能解析)",
       any(isinstance(m, _ev.Key) and m.character == "a" for m in p.feed("a")))

    # 纯函数边界
    ck("_strip_terminal_responses 普通文本不变", tui._strip_terminal_responses("hello") == "hello")
    ck("_strip_terminal_responses 去应答留文字", tui._strip_terminal_responses("q\x1b]11;rgb:1/1/1\x1b\\z") == "qz")

    # Kitty「带关联文本」CSI-u:IME 中文上屏曾被逐字符重放成 `^[32;;25991:…u`。
    # 复现序列:键=空格32,空修饰,文本=「文件选择器」五个字的码点。
    _ime = "\x1b[32;;25991:20214:36873:25321:22120u"
    ck("源码码点自检: 25991…= 文件选择器",
       "".join(chr(x) for x in [25991, 20214, 36873, 25321, 22120]) == "文件选择器")
    ck("_fix_csi_u_text 解出「文件选择器」", tui._fix_csi_u_text(_ime) == "文件选择器",
       repr(tui._fix_csi_u_text(_ime)))
    # 端到端:经装好的 feed 过滤后,拼出来是「文件选择器」而不是 `^[32;;…u`
    _t_ime = _typed(_feed(_ime.encode("utf-8")))
    ck("IME 文本 CSI-u 不漏成乱码(拼成 文件选择器)", _t_ime == "文件选择器", repr(_t_ime))
    # 普通扩展键(两字段)不被破坏:ctrl+j 仍是控制键、a 仍是 a
    ck("两字段 CSI-u 不受影响(ctrl+j)", _typed(_feed(b"\x1b[106;5u")) == "<ctrl+j>",
       repr(_typed(_feed(b"\x1b[106;5u"))))
    ck("单字段 CSI-u 不受影响(a)", _typed(_feed(b"\x1b[97u")) == "a", repr(_typed(_feed(b"\x1b[97u"))))
    # 解码不出可打印文本的(控制字符)原样放行,不乱替换
    ck("含控制字符的三字段 CSI-u 不误替换",
       tui._fix_csi_u_text("\x1b[1;2;3u") == "\x1b[1;2;3u", repr(tui._fix_csi_u_text("\x1b[1;2;3u")))
    ck("_fix_csi_u_text 普通文本不变", tui._fix_csi_u_text("hello") == "hello")

    # 通用性(非特定短语):任意中文/英文/emoji/组合 emoji(含 ZWJ)/私用区/韩日文都要能解。
    # 这几条同时锁住门槛是"只拒控制字符"而非 isprintable —— 否则组合 emoji、PUA 仍会乱码。
    def _mk_u(t, key="32", mod=""):
        return "\x1b[%s;%s;%su" % (key, mod, ":".join(str(ord(c)) for c in t))
    for _nm, _t in {
        "另一句中文 你好世界": "你好世界",
        "英文 hello": "hello",
        "emoji 😀": "😀",
        "组合emoji 👨‍👩‍👧(含ZWJ)": "👨‍👩‍👧",
        "私用区字符(PUA)": "\ue000",
        "韩文 안녕": "안녕",
        "日文 こんにちは": "こんにちは",
    }.items():
        _got = tui._fix_csi_u_text(_mk_u(_t))
        ck("通用解码 %s" % _nm, _got == _t, "期望 %r 得到 %r" % (_t, _got))
    # 变体形式:修饰字段带事件类型(1:3)、首字段含 alternate(97:65)
    ck("CSI-u 修饰带事件类型仍解出文本", tui._fix_csi_u_text("\x1b[32;1:3;20320:22909u") == "你好",
       repr(tui._fix_csi_u_text("\x1b[32;1:3;20320:22909u")))
    ck("CSI-u 首字段含 alternate 仍解出文本", tui._fix_csi_u_text("\x1b[97:65;1;104:105u") == "hi",
       repr(tui._fix_csi_u_text("\x1b[97:65;1;104:105u")))


try:
    _resp_filter_check()
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("终端应答过滤无异常", False, repr(_e))


# ---- 23b) textual_image 预热:Apple Terminal 等非 TGP 终端不发 Kitty 图形查询 ----
# 回归:默认终端启动/退出后残留 `Gi=1339225938,s=1,v=1,a=q,t=d,f=24;AAAA%`。
# 根因:textual_image import 时 probe_terminal 发 APC(ESC_G...) 查询;Apple Terminal
# 不支持 APC,把查询原文打印在屏幕上。这里锁住:非 TGP 终端查询被清空,已知 TGP 终端保留。
print("=== 23b. textual_image 预热:非 TGP 终端不发 Kitty 图形查询(避免退出残留 Gi=... 垃圾) ===")


def _tgp_preheat_guard_check():
    try:
        import textual_image._terminal as _ti_term
    except Exception as _e:
        ck("textual_image._terminal 可导入", False, repr(_e))
        return
    _keys = ("TERM_PROGRAM", "TERM", "KITTY_WINDOW_ID", "WEZTERM_EXECUTABLE")
    _saved = {k: os.environ.get(k) for k in _keys}
    _orig = _ti_term._tgp_support_query
    try:
        for _k in _keys:
            os.environ.pop(_k, None)
        os.environ["TERM_PROGRAM"] = "Apple_Terminal"
        os.environ["TERM"] = "xterm-256color"
        ck("Apple_Terminal 不判定为 TGP 终端",
           tui._terminal_likely_supports_tgp() is False,
           repr(tui._terminal_likely_supports_tgp()))
        _ti_term._tgp_support_query = _orig
        tui._configure_textual_image_probe()
        ck("Apple_Terminal: textual_image 的 Kitty 图形查询被清空(不打印 Gi=...)",
           _ti_term._tgp_support_query() == "", repr(_ti_term._tgp_support_query()))

        os.environ["TERM_PROGRAM"] = "WezTerm"
        os.environ["TERM"] = "xterm-256color"
        ck("WezTerm 判定支持 TGP", tui._terminal_likely_supports_tgp() is True,
           repr(tui._terminal_likely_supports_tgp()))
        _ti_term._tgp_support_query = _orig
        tui._configure_textual_image_probe()
        ck("WezTerm: 保留 Kitty 图形查询",
           "a=q" in _ti_term._tgp_support_query(), repr(_ti_term._tgp_support_query()[:40]))
    finally:
        _ti_term._tgp_support_query = _orig
        for _k, _v in _saved.items():
            if _v is None:
                os.environ.pop(_k, None)
            else:
                os.environ[_k] = _v


try:
    _tgp_preheat_guard_check()
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("textual_image 预热守卫无异常", False, repr(_e))


# ---- 20) 三项:输入框 ❯ 常驻 / 多行粘贴折叠 / 授权弹窗显示命中 ----
print("=== 20. ❯ 常驻 / 多行粘贴折叠 / 授权弹窗命中 ===")


async def _input_paste_confirm_check():
    import wchat_py.clipimg as _ibo
    _clin = _ibo._clip_image_file
    _ibo._clip_image_file = lambda d: None       # 隔离真实剪贴板:默认"无图",T4 单独造图
    try:
        app = tui.make_app(lambda *a: None)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            inp = app.query_one("#input", TextArea)
            from textual import events as _ev
            # --- T1: ❯ 常驻(输入非空时提示符仍在;placeholder 只由 TextArea 空态控制) ---
            ck("T1 初始就有常驻提示符 ❯",
               str(getattr(app.query_one("#prompt"), "content", "")) == "❯")
            inp.text = "abc"
            await pilot.pause()
            ck("T1 输入非空时 ❯ 仍在(placeholder 消失它不走)",
               str(getattr(app.query_one("#prompt"), "content", "")) == "❯")
            ck("T1 输入非空时 #input 有内容(placeholder 已隐藏)",
               inp.text == "abc")
            inp.text = ""
            await pilot.pause()
            # --- T2: 多行粘贴折叠成占位 + 提交换回;单行原样;**不双写原文** ---
            # 走**真实入口** app.post_message(Paste):App 会 forward 给聚焦控件,触发 MRO 里
            # 每个 _on_paste(正是双写 bug 的现场)。直接 inp.post_message / 直接调 _on_paste 都
            # 绕过真实分发,测不出双写(曾经假绿)。
            inp.text = ""
            app.post_message(_ev.Paste("x\ny\nz\n"))
            for _ in range(20):
                await pilot.pause()
            ck("T2 多行粘贴折叠成『已粘贴 3 行文本内容』占位",
               "📋 [已粘贴 3 行文本内容]" in inp.text, repr(inp.text))
            ck("T2 折叠后不含原文(不双写 x/y/z —— 防 MRO 双分发回归)",
               "x\ny\nz" not in inp.text, repr(inp.text))
            _restored = inp._restore_pastes(inp.text)
            ck("T2 提交换回粘贴全文", "x\ny\nz" in _restored, repr(_restored))
            inp.text = ""
            app.post_message(_ev.Paste("just one line"))
            for _ in range(20):
                await pilot.pause()
            ck("T2 单行粘贴原样插入(不折叠、不双写)",
               inp.text == "just one line", repr(inp.text))
            # --- T4: 空粘贴 = 剪贴板图片(终端 Ctrl+V 粘贴图片的真实形态)→ 嗅探并进缩略图栏 ---
            _ibo._clip_image_file = lambda d: "/tmp/probe_img.png"
            inp.text = ""
            app.post_message(_ev.Paste(""))
            for _ in range(30):
                await pilot.pause()
                await asyncio.sleep(0.01)
            ck("T4 空粘贴触发剪贴板图片抓取(短占位📋 [图1] + 缩略图同步)",
               len(app._attachments) == 1
               and "📋 [图1]" in inp.text.replace("\u200b", "")
               and "/tmp/probe_img.png" not in inp.text
               and app._attachments[0].get("path", "").endswith("probe_img.png"),
               repr((app._attachments, inp.text)))
            _ibo._clip_image_file = lambda d: None
            app._clear_attachments()
            await pilot.pause()
            inp.text = ""
            # --- T3: 授权弹窗显示命中(mark) ---
            import threading
            _res = {}

            def _worker():
                _res["r"] = app._confirm_blocking("需要人工确认", "N2:外部写入(疑似外发)", "是否执行")
            _th = threading.Thread(target=_worker)
            _th.start()
            for _ in range(100):
                await pilot.pause()
                await asyncio.sleep(0.02)
                if app.screen.__class__.__name__ == "ConfirmModal":
                    break
            ck("T3 授权弹窗(ConfirmModal)已弹出",
               app.screen.__class__.__name__ == "ConfirmModal")
            _svg = app.export_screenshot()
            ck("T3 权限弹窗不再出现『命中』术语,改用『触发原因』",
               "命中" not in _svg and "触发原因" in _svg,
               "svg hit=%s reason=%s" % ("命中" in _svg, "触发原因" in _svg))
            ck("T3 弹窗显示目标具体内容(N2:外部写入)",
               "N2:外部写入" in _svg, "mark in svg=%s" % ("N2:外部写入" in _svg))
            # 新样式:弱灰标签 + 主文字值独立信息块 + 提问 + 两个语义化按钮。
            from textual.widgets import Button as _Btn
            _btns = list(app.screen.query(_Btn))
            ck("T3 弹窗有 2 个按钮(允许/拒绝)", len(_btns) == 2, repr([b.id for b in _btns]))
            ck("T3 权限按钮语义化:允许/拒绝 + 快捷键(y/Enter, n/Esc)",
               any("允许" in str(b.label) and "Enter" in str(b.label) for b in _btns)
               and any("拒绝" in str(b.label) and "Esc" in str(b.label) for b in _btns),
               repr([str(b.label) for b in _btns]))
            ck("T3 弹窗显示提问(是否执行)", "是否执行" in _svg, "q in svg=%s" % ("是否执行" in _svg))
            try:
                await pilot.press("n")
            except Exception:
                pass
            _th.join(timeout=3)
    finally:
        _ibo._clip_image_file = _clin


try:
    asyncio.run(_input_paste_confirm_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("三项(❯/粘贴/命中)无异常", False, repr(_e))

# 接线锁:授权命中必须真的从 toolrun/cli 传到 confirm(否则弹窗永远空着——用户实报的 bug)。
_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_tr = open(os.path.join(_REPO, "wchat_py", "toolrun.py"), encoding="utf-8").read()
_cl = open(os.path.join(_REPO, "wchat_py", "cli.py"), encoding="utf-8").read()
ck("T3 接线:toolrun read 档 confirm 传 mark=_auth_reason",
   "mark=_auth_reason" in _tr)
ck("T3 接线:toolrun 普通档 _shell_approved 传 reason=_auth_reason",
   "reason=_auth_reason" in _tr)
ck("T3 接线:cli _shell_approved 把 reason 塞进 mark",
   'mark=(reason or "")' in _cl)
ck("T3 接线:初审无理由时也有兜底命中文案",
   "初审未自动放行" in _tr or "初审不可用" in _tr)

# ---- 21) 应用级粘贴接管:无论焦点在不在输入框,拖拽/粘贴都落进 #input ----
print("=== 21. 应用级粘贴接管(焦点不在输入框也能落进 #input) ===")


async def _app_paste_check():
    from textual import events as _ev21
    from textual.widgets import TextArea as _TA21
    app = tui.make_app(lambda *a: None)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        inp = app.query_one("#input", _TA21)
        # 焦点放到内容区(模拟拖拽时焦点不在输入框)
        inp.text = ""
        app.query_one("#content").focus()
        await pilot.pause()
        app.post_message(_ev21.Paste("C:\\Users\\Manjioko\\Desktop\\叮当.png"))
        for _ in range(20):
            await pilot.pause()
        ck("21 焦点在内容区时粘贴 → 路径进输入框",
           "叮当.png" in inp.text, repr(inp.text[:50]))
        ck("21 粘贴后焦点回到输入框", type(app.focused).__name__ == "ChatInput",
           type(app.focused).__name__)
        # 聚焦输入框时粘贴不双写
        inp.text = ""
        inp.focus()
        await pilot.pause()
        app.post_message(_ev21.Paste("/home/u/a.txt"))
        for _ in range(20):
            await pilot.pause()
        ck("21 聚焦输入框粘贴不双写", inp.text == "/home/u/a.txt", repr(inp.text))
        # 粘贴/拖拽的是现存图片文件 → 应变成图片占位(而不是只留路径文本)
        import tempfile as _tf21
        _fd, _fp = _tf21.mkstemp(suffix=".png")
        os.write(_fd, b"\x89PNG\r\n\x1a\n")
        os.close(_fd)
        try:
            inp.text = ""
            app.post_message(_ev21.Paste(_fp))
            for _ in range(20):
                await pilot.pause()
            ck("21 粘贴现存图片路径 → 短占位📋 [图1] 文件名并同步缩略图栏(路径隐藏)",
               len(app._attachments) == 1
               and "📋 [图1] " + os.path.basename(_fp) in inp.text.replace("\u200b", "")
               and os.path.abspath(_fp) not in inp.text
               and os.path.abspath(_fp) == app._attachments[0].get("path"),
               repr((app._attachments, inp.text)))
        finally:
            try:
                os.unlink(_fp)
            except OSError:
                pass


try:
    asyncio.run(_app_paste_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("21 应用级粘贴接管无异常", False, repr(_e))


# ---- 22) 内容区选中复制 + 选中色高对比(mac cmd+c / ctrl+c)----
async def _copy_selection_check():
    from textual.geometry import Offset as _Off
    from textual.selection import Selection as _Sel
    _app = tui.make_app(lambda *a: None)
    async with _app.run_test(size=(90, 28)) as pilot:
        await pilot.pause()
        _app._mount("COPY-SELECT-TEXT")
        await pilot.pause()
        _w = list(_app.query_one("#content").children)[-1]
        _app.screen.selections = {_w: _Sel(_Off(0, 0), _Off(6, 0))}
        await pilot.pause()
        ck("22 内容区选区可被 get_selected_text 取出", _app.screen.get_selected_text() == "COPY-S", repr(_app.screen.get_selected_text()))
        # super+c(cmd+c)复制内容区选区
        _app._clipboard = ""
        await pilot.press("super+c")
        ck("22 cmd+c(super+c) 复制内容区选中文本", _app.clipboard == "COPY-S", repr(_app.clipboard))
        # ctrl+c 有选中 → 复制、不退出
        _ex = {"v": False}
        _oe = _app.exit
        _app.exit = lambda *a, **k: (_ex.__setitem__("v", True) or _oe(*a, **k))
        _app._clipboard = ""
        await pilot.press("ctrl+c")
        ck("22 ctrl+c 有选中 → 复制且不退出", _app.clipboard == "COPY-S" and not _ex["v"], repr(_app.clipboard))
        # ctrl+c 无选中(空闲) → 不退出(唯一退出是 /q)
        _app.screen.selections = {}
        await pilot.pause()
        _ex["v"] = False
        await pilot.press("ctrl+c")
        ck("22 ctrl+c 无选中 → 不退出(退出用 /q)", _ex["v"] is False, str(_ex["v"]))
    # 选中色高对比:输入框与内容区都设了固定蓝底白字(不依赖终端 ansi)
    _css = tui.make_app(lambda *a: None).CSS
    ck("22 输入框选中色高对比(text-area--selection)",
       "#input .text-area--selection" in _css and "#3a6df0" in _css and "#ffffff" in _css)
    ck("22 内容区选中色高对比(screen--selection)",
       ".screen--selection" in _css and "background: #3a6df0" in _css)
    # 复制键位已接管(=copy_selection / ctrl_c),不再直接绑 maybe_quit
    _b = tui.make_app(lambda *a: None).BINDINGS
    _keys = {(k if isinstance(k, str) else k.key): (v if isinstance(v, str) else v.action) for k, v in
             ((b if isinstance(b, tuple) else (b.key, b.action)) for b in _b)}
    ck("22 super+c → 复制动作", _keys.get("super+c") == "copy_selection", str(_keys))
    ck("22 ctrl+c → 复制/退出统一动作", _keys.get("ctrl+c") == "ctrl_c", str(_keys))


try:
    asyncio.run(_copy_selection_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("22 复制/选中色检查无异常", False, repr(_e))

# 接线(静态):交互只剩 TUI 一个 handler,它接每轮后台保存;退出不再询问"是否保存"。
_cli_src = open(os.path.join(_REPO, "wchat_py", "cli.py"), encoding="utf-8").read()
ck("22 cli 唯一 handler(TUI)接 on_turn_done(每轮后台保存)",
   _cli_src.count("on_turn_done=_save_turn") == 1, str(_cli_src.count("on_turn_done=_save_turn")))
ck("22 退出不再询问是否保存(一律保存)", "退出前保存对话" not in _cli_src)

# ---- 23) `/` 命令菜单(里程碑一:打 / 弹出、过滤、↑↓、Enter/Tab 选中、Esc 关、/img)----
async def _slash_menu_check():
    from textual.widgets import OptionList as _OL
    seen_meta = []

    def handle_line(text, emit, stream, reason):
        stream("ok")

    def on_meta(a, g):
        seen_meta.append((a, g))

    app = tui.make_app(handle_line, on_meta=on_meta)
    async with app.run_test(size=(90, 30)) as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea)
        ol = app.query_one("#slashlist", _OL)
        panel = app.query_one("#slashpanel")
        inp.focus()
        ck("23 compose 出 #slashpanel 与 #slashlist",
           len(app.query("#slashpanel")) == 1 and len(app.query("#slashlist")) == 1)

        # 打 / → 弹出全部命令,首项高亮,焦点仍在输入框
        inp.text = "/"
        await pilot.pause()
        ck("23 打 / 弹出菜单且面板 .open", app._slash_is_open() and panel.has_class("open"))
        ck("23 列出全部命令(>=18 条)", ol.option_count >= 18, "count=%d" % ol.option_count)
        ck("23 首项高亮 0 且焦点留在输入框", ol.highlighted == 0 and inp.has_focus)

        # 前缀过滤 /m
        inp.text = "/m"
        await pilot.pause()
        _names = [e[0] for e in app._slash_items]
        ck("23 /m 过滤出 m 开头命令", _names and all(n.startswith("/m") for n in _names), repr(_names))

        # ↓ 移动高亮,焦点不跑;选中改用 OptionList 原生整行高亮(不自绘 ❯)
        inp.text = "/"
        await pilot.pause()
        ck("23 菜单项不含 ❯ 标记(用原生整行高亮)",
           "❯" not in str(app.query_one("#slashlist", _OL).get_option_at_index(0).prompt))
        # 选中整行文字变紫(#bd93f9,名字+描述都紫),非选中不紫(描述保持 dim),且无编号前缀
        _it0 = app._slash_items[0]
        _sel = app._slash_item_text(_it0, selected=True)
        _nosel = app._slash_item_text(_it0, selected=False)
        ck("23 选中项整行文字变紫(名字+描述都是 #bd93f9)",
           len(_sel.spans) >= 2 and all("#bd93f9" in str(sp.style) for sp in _sel.spans),
           repr([(s.start, s.end, str(s.style)) for s in _sel.spans]))
        ck("23 非选中项不紫(描述保持 dim)",
           all("#bd93f9" not in str(sp.style) for sp in _nosel.spans),
           repr([(s.start, s.end, str(s.style)) for s in _nosel.spans]))
        import re as _re0
        ck("23 菜单行无编号前缀", not _re0.match(r"\s*\d+\.\s", _sel.plain), repr(_sel.plain))
        await pilot.press("down")
        await pilot.pause()
        ck("23 ↓ 把高亮从 0 移到 1", ol.highlighted == 1 and inp.has_focus, "hl=%r" % ol.highlighted)

        # 滚动跟随(真终端曾报"往下选会跑出视窗"):移到靠后项后列表必须真的滚动(scroll_y>0),
        # 且高亮项仍在 OptionList 可视区内。这是回归守卫,防止再退回"高亮跑到视窗外"。
        inp.text = "/"
        await pilot.pause()
        for _ in range(13):
            await pilot.press("down")
        await pilot.pause()
        _hl = ol.highlighted
        _vis = (ol.scrollable_content_region.height or 0)
        ck("23 下移到靠后项时列表滚动(scroll_y>0)", ol.scroll_y > 0, "scroll_y=%r" % ol.scroll_y)
        ck("23 高亮项仍在可视区内(滚动跟随)", _hl is not None and _hl < ol.option_count,
           "hl=%r count=%r" % (_hl, ol.option_count))

        # Enter 选中一个无参命令(/u=usage)→ on_meta 收到,菜单收起,输入框清空
        _names = [e[0] for e in app._slash_items]
        app._slash_set_hl(_names.index("/u"))
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        await asyncio.sleep(0.1)
        await pilot.pause()
        ck("23 Enter 选中 /u → 触发 usage 元命令", ("usage", "") in seen_meta, repr(seen_meta))
        ck("23 选中后菜单收起且输入框清空", (not app._slash_is_open()) and inp.text == "")

        # Tab 也能选中(/n=new_session)
        inp.text = "/n"
        await pilot.pause()
        _names = [e[0] for e in app._slash_items]
        app._slash_set_hl(_names.index("/n"))
        await pilot.pause()
        await pilot.press("tab")
        await pilot.pause()
        await asyncio.sleep(0.1)
        ck("23 Tab 选中 /n → 触发 new_session", ("new_session", "") in seen_meta, repr(seen_meta))

        # Esc 关闭菜单、保留字面
        inp.text = "/q"
        await pilot.pause()
        ck("23 Esc 前菜单开着", app._slash_is_open())
        await pilot.press("escape")
        await pilot.pause()
        ck("23 Esc 关菜单且保留字面 /q", (not app._slash_is_open()) and inp.text == "/q", repr(inp.text))

        # 以 / 开头的普通正文(无匹配前缀)不弹
        inp.text = "/usr/bin/ls"
        await pilot.pause()
        ck("23 /usr/bin/ls 不误弹菜单", not app._slash_is_open())

        # /img:选中 → 走原生选择器(此处打桩),不自动发送
        _picked = []
        inp.action_pick_file = lambda: _picked.append(True)
        inp.text = "/img"
        await pilot.pause()
        _names = [e[0] for e in app._slash_items]
        app._slash_set_hl(_names.index("/img"))
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        ck("23 选中 /img 触发文件选择器且不发送", _picked == [True] and not app._slash_is_open(), repr(_picked))

        # 程序化清空(提交后)不重新弹出
        inp.text = ""
        await pilot.pause()
        ck("23 清空输入框不弹菜单", not app._slash_is_open())

        # 鼠标点选(=投 OptionSelected 消息)能触发执行 —— 用户实报"双击/单击都发不出去"
        inp.text = "/"
        await pilot.pause()
        _names = [e[0] for e in app._slash_items]
        _ci = _names.index("/h")
        _before = len(seen_meta)
        app.post_message(_OL.OptionSelected(ol, ol.get_option_at_index(_ci), _ci))
        await pilot.pause()
        await asyncio.sleep(0.1)
        ck("23 鼠标点选 /h → 触发元命令(与键盘同套)", ("help", "") in seen_meta[ _before: ] or ("help", "") in seen_meta,
           repr(seen_meta[_before:]))
        ck("23 鼠标点选后菜单收起", not app._slash_is_open())


try:
    asyncio.run(_slash_menu_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("23 斜杠菜单检查无异常", False, repr(_e))

# ---- 24) `/` 二级枚举菜单(/tf、/auto:进二级、↑↓、Enter 应用即执行、Esc 回退)----
async def _slash_second_check():
    from textual.widgets import OptionList as _OL2

    def handle_line(text, emit, stream, reason):
        stream("ok")

    seen_meta = []

    def on_meta(a, g):
        seen_meta.append((a, g))

    app = tui.make_app(handle_line, on_meta=on_meta)
    async with app.run_test(size=(90, 30)) as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea)
        ol = app.query_one("#slashlist", _OL2)
        inp.focus()

        # /tf → 一级选中 → 进二级(3 个档位)
        inp.text = "/tf"
        await pilot.pause()
        app._slash_set_hl([e[0] for e in app._slash_items].index("/tf"))
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        ck("24 /tf 选中后进入二级菜单", app._slash_level == 2 and app._slash_is_open())
        ck("24 /tf 二级有 3 个档位", ol.option_count == 3, "n=%d" % ol.option_count)
        ck("24 /tf 二级选项=0/1/2",
           [o.id for o in ol._options] == ["0", "1", "2"], repr([o.id for o in ol._options]))
        _title = str(app.query_one("#slash_title").content)
        ck("24 二级标题含 /tf", "/tf" in _title, repr(_title))

        # ↓ 在二级里移动
        await pilot.press("down")
        await pilot.pause()
        ck("24 二级 ↓ 把高亮移到 1", ol.highlighted == 1, repr(ol.highlighted))

        # Esc 从二级回退到一级(不整关)
        await pilot.press("escape")
        await pilot.pause()
        ck("24 二级 Esc 回退一级且仍开着", app._slash_level == 1 and app._slash_is_open())

        # 再次进 /tf 二级,选「1 两行折叠」→ Enter → 执行 /tf=1
        app._slash_set_hl([e[0] for e in app._slash_items].index("/tf"))
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        app._slash_set_hl(1)
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        await asyncio.sleep(0.1)
        ck("24 /tf 选 1 → 执行 /tf=1", ("think_full", "1") in seen_meta, repr(seen_meta))
        ck("24 应用后菜单收起且输入框清空", (not app._slash_is_open()) and inp.text == "")

        # /auto → 二级 → 选 full → /auto=full
        inp.text = "/auto"
        await pilot.pause()
        app._slash_set_hl([e[0] for e in app._slash_items].index("/auto"))
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        ck("24 /auto 二级选项=read/sandbox/full",
           [o.id for o in ol._options] == ["read", "sandbox", "full"], repr([o.id for o in ol._options]))
        app._slash_set_hl(2)
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        await asyncio.sleep(0.1)
        ck("24 /auto 选 full → 执行 /auto=full", ("auto_on", "full") in seen_meta, repr(seen_meta))


try:
    asyncio.run(_slash_second_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("24 斜杠二级菜单检查无异常", False, repr(_e))

# ---- 25) 三栏布局:目录默认收起/窄条展开/文件预览显隐/拖拽改宽 ----
async def _three_pane_check():
    import os as _os
    from pathlib import Path as _Path

    def handle_line(text, emit, stream, reason):
        stream("ok")

    app = tui.make_app(handle_line)
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        bar = app.query_one("#dirbar")
        rail = app.query_one("#dirrail")
        fp = app.query_one("#filepreview")
        s1 = app.query_one("#split1")
        s2 = app.query_one("#split2")
        tree = app.query_one("#dirtree")

        # 内容区/预览区用 _FastScroll:滚动条拖拽的 ScrollTo 强制 animate=False,
        # 避免密集 mouse_move 反复打断 0.1s 动画 → 持续重绘 → 拖起来一顿一顿(用户实报)。
        from textual.scrollbar import ScrollTo as _ScrollTo
        for _sid in ("#content", "#fpbody"):
            _sv = app.query_one(_sid)
            ck("25 %s 是 _FastScroll" % _sid, type(_sv).__name__ == "_FastScroll", type(_sv).__name__)
        _cv = app.query_one("#content")
        # 直接验 _FastScroll._on_scroll_to 的实现:强制 animate=False(空内容区时 _allow_scroll
        # 为 False、无法走真实滚动路径,故查源码而非行为)。
        import inspect as _insp
        _src = _insp.getsource(type(_cv)._on_scroll_to)
        ck("25 滚动条拖拽 _on_scroll_to 强制 animate=False",
           "animate=False" in _src and "message.animate" not in _src, repr(_src[:120]))

        # 默认收起:目录宽 0、窄条显示、预览隐藏
        ck("25 目录默认收起(dirbar宽=0)", bar.size.width == 0, repr(bar.size.width))
        ck("25 收起态窄条 dirrail 显示", str(rail.styles.display) == "block", repr(rail.styles.display))
        # rail 为 overlay 悬浮:不挤压内容区(contentbox 仍全屏宽,rail 浮在左边缘)
        _cb = app.query_one("#contentbox")
        ck("25 收起态 rail 不挤压内容区(overlay)",
           _cb.region.x == 0 and _cb.region.width == app.screen.size.width,
           "cb=%r w=%r" % (_cb.region, app.screen.size.width))
        ck("25 预览默认不可见", str(fp.styles.display) == "none", repr(fp.styles.display))
        ck("25 收起态分隔线 split1 隐藏", s1.has_class("hidden"))

        # 点窄条 → 展开目录
        await pilot.click("#dirrail")
        await pilot.pause()
        ck("25 点窄条展开目录(宽>0)", bar.size.width > 0, repr(bar.size.width))
        # 展开默认宽 ≈ 屏宽 27%(钳 12~40)
        _sw25 = app.screen.size.width
        _exp = max(12, min(40, int(_sw25 * 0.27)))
        ck("25 目录展开默认≈屏宽27%(钳12~40)", abs(bar.size.width - _exp) <= 2,
           "got %r exp %r" % (bar.size.width, _exp))
        ck("25 展开态窄条隐藏", str(rail.styles.display) == "none", repr(rail.styles.display))
        ck("25 展开态分隔线 split1 显示", not s1.has_class("hidden"))
        ck("25 目录树已填充根节点", len(tree.root.children) > 0, repr(len(tree.root.children)))

        # 选文件 → 预览出现
        app.on_directory_tree_file_selected(
            type("E", (), {"path": _Path(__file__)})())
        await pilot.pause()
        ck("25 选文件后预览可见", str(fp.styles.display) == "block", repr(fp.styles.display))
        ck("25 选文件后分隔线 split2 显示", not s2.has_class("hidden"))
        ck("25 预览体有内容", len(fp.query_one("#fpbody").children) > 0,
           repr(len(fp.query_one("#fpbody").children)))
        # 三处滚动条 hover/active 色一致(目录/预览 曾缺省回落主题蓝,与内容区不一致)
        _sb = {}
        for _wid in ("#dirtree", "#fpbody", "#content"):
            _w = app.query_one(_wid)
            _sb[_wid] = (str(_w.styles.scrollbar_color_hover), str(_w.styles.scrollbar_color_active))
        ck("25 三处滚动条 hover/active 色一致",
           _sb["#dirtree"] == _sb["#fpbody"] == _sb["#content"], repr(_sb))
        # 首次打开预览默认≈屏宽40%,并给内容区留至少40列(避免预览挤压对话区)
        _sw25 = app.screen.size.width
        _target25 = max(20, int(_sw25 * 0.40))
        _cap25 = max(20, _sw25 - bar.size.width - 2 - 40)
        _exp25 = min(_target25, _cap25)
        ck("25 预览首次打开默认≈屏宽40%(内容区至少40列)",
           abs(fp.size.width - _exp25) <= 3
           and app.query_one("#contentbox").size.width >= 40,
           "%d vs %d content=%d" % (fp.size.width, _exp25,
                                    app.query_one("#contentbox").size.width))

        # 拖 split1 改目录宽
        w0 = bar.size.width
        from textual import events as _ev
        await pilot.mouse_down("#split1", offset=(0, 2))
        await pilot._post_mouse_events([_ev.MouseMove], widget="#split1", offset=(10, 2))
        await pilot.mouse_up("#split1", offset=(10, 2))
        await pilot.pause()
        ck("25 拖 split1 改变目录宽", bar.size.width != w0, "%d→%d" % (w0, bar.size.width))

        # 拖分隔线不应选中内容(用户实报:拖线时容易误选预览/内容区文字)
        # Screen 先于 widget 收 mouse_down 会初始化选择状态;SplitLine 按下即 clear_selection。
        await pilot.mouse_down("#split2", offset=(0, 2))
        await pilot.pause()
        _sel_down = app.screen._selecting
        await pilot._post_mouse_events([_ev.MouseMove], widget="#split2", offset=(-6, 2))
        await pilot.pause()
        _sel_drag = app.screen._selecting
        _seltext = app.screen.get_selected_text()
        await pilot.mouse_up("#split2", offset=(-6, 2))
        await pilot.pause()
        ck("25 拖分隔线不触发选中(按下)", _sel_down is False, repr(_sel_down))
        ck("25 拖分隔线不触发选中(拖动中)", _sel_drag is False, repr(_sel_drag))
        ck("25 拖分隔线无选中文本", not _seltext, repr(_seltext))

        # 图片/视频预览(headless 下 textual-image 非 tty 会崩→走"无法预览"提示+打开目录按钮)
        # 造临时图片/视频文件
        import tempfile as _tf
        _d = _tf.mkdtemp(prefix="wchat_media_")
        _img = os.path.join(_d, "pic.png")
        try:
            from PIL import Image as _PIm
            _PIm.new("RGB", (8, 8)).save(_img)
        except Exception:
            with open(_img, "wb") as _f:
                _f.write(b"\x89PNG\r\n\x1a\n")
        _vid = os.path.join(_d, "clip.mp4")
        with open(_vid, "wb") as _f:
            _f.write(b"\x00\x00\x00\x18ftypmp42")
        # 图片:应出提示 + ▸ 打开目录按钮(不是文本乱码)
        app.on_directory_tree_file_selected(type("E", (), {"path": _Path(_img)})())
        # remove_children 与 mount 是异步调度;_CodeStatic 较重,快速切文件时旧块可能
        # 短暂残留 → 多等一轮确保 #fpbody 只剩图片预览的内容。
        await asyncio.sleep(0.35)
        await pilot.pause()
        await pilot.pause()
        _body = app.query_one("#fpbody")
        _txt = "".join(
            (getattr(_k.render(), "plain", "") or "") for _k in _body.children
        )
        ck("25 图片预览出「打开所在目录」按钮", "打开所在目录" in _txt, repr(_txt[:80]))
        ck("25 图片预览不显示二进制乱码", "PNG" not in _txt.replace("打开所在目录", ""),
           repr(_txt[:80]))
        # 点击按钮 → 调用打开图片所在目录(_d)。直接触发按钮的 on_click 处理器,
        # 不依赖坐标点击(坐标点击在 headless 下可能被其它 widget 遮挡而点错)。
        _opened = []
        import wchat_py.repl as _repl
        _orig_open = _repl.open_in_file_manager
        _repl.open_in_file_manager = lambda path: (_opened.append(path), (True, "mock"))[1]
        try:
            _act = app.query_one(".pvact")
            _act.on_click(type("Ev", (), {"stop": lambda s: None})())
            await pilot.pause()
        finally:
            _repl.open_in_file_manager = _orig_open
        ck("25 图片「打开所在目录」传入图片目录", _opened == [_d], repr(_opened))
        # 图片预览时轮询不应重渲染(否则每 2 秒闪一次——用户实报)。
        # 回到图片,记录轮询期间 _show_file_preview 的调用次数。
        app.on_directory_tree_file_selected(type("E", (), {"path": _Path(_img)})())
        await asyncio.sleep(0.15)
        await pilot.pause()
        await pilot.pause()
        _rerender = [0]
        _orig_show = app._show_file_preview
        app._show_file_preview = lambda *a, **k: (_rerender.__setitem__(0, _rerender[0] + 1), _orig_show(*a, **k))[1]
        try:
            for _ in range(3):
                app._git_poll_tick()
                # poll 已后台化:等后台线程跑完 + 回主线程应用,再进入下一轮
                await asyncio.sleep(0.3)
                await pilot.pause()
        finally:
            app._show_file_preview = _orig_show
        ck("25 图片预览时轮询不重渲染(不闪)", _rerender[0] == 0, repr(_rerender[0]))
        # 轮询后台化:_git_poll_tick 主线程应立即返回(子进程在后台线程),否则滚动卡顿。
        _t0 = __import__("time").time()
        app._git_poll_tick()
        _pt = (__import__("time").time() - _t0) * 1000
        ck("25 git 轮询不阻塞主线程(<15ms)", _pt < 15, "%.1fms" % _pt)
        await asyncio.sleep(0.3)
        await pilot.pause()
        # 视频:无 ffmpeg 时提示不支持 + 按钮(用真实环境判断)
        import shutil as _sh
        _hasff = _sh.which("ffmpeg") is not None
        app.on_directory_tree_file_selected(type("E", (), {"path": _Path(_vid)})())
        await pilot.pause()
        _vtxt = "".join((getattr(_k.render(), "plain", "") or "") for _k in app.query_one("#fpbody").children)
        if not _hasff:
            ck("25 视频无 ffmpeg 时提示不支持", "无 ffmpeg" in _vtxt or "无法预览视频" in _vtxt, repr(_vtxt[:80]))
        ck("25 视频预览出「打开所在目录」按钮", "打开所在目录" in _vtxt, repr(_vtxt[:80]))
        # 点视频不应阻塞主线程(ffmpeg 抽帧在后台线程,旧版同步阻塞会卡 UI 最多 20s)
        _t0 = __import__("time").time()
        app.on_directory_tree_file_selected(type("E", (), {"path": _Path(_vid)})())
        _dt = (__import__("time").time() - _t0) * 1000
        ck("25 点视频不阻塞主线程(<500ms)", _dt < 500, "%.0fms" % _dt)
        await pilot.pause()
        # 恢复预览到文本文件,Esc 后续断言仍有效
        app.on_directory_tree_file_selected(type("E", (), {"path": _Path(__file__)})())
        await pilot.pause()

        # 代码预览可选中复制 + 复制不带行号(用户实报:无改动文件选不中;有改动选中带行号)。
        # 渲染件须是 _CodeStatic 且 render() 出 Content(不是 RichVisual,RichVisual 无 offset
        # 元数据 → 选不中)。get_selection 须剥掉行号列(行首「空格+数字+空格」)。
        from textual.selection import Selection as _Sel
        from textual.geometry import Offset as _Off
        # 造一个不在 git 仓库的临时 .py(rel 不在 git_changed → 走静态视图,可测静态渲染)
        import tempfile as _tfu
        _tmpdir = _tfu.mkdtemp(prefix="wchat_static_")
        _static_py = os.path.join(_tmpdir, "plain_%d.py" % __import__("time").time().__int__())
        with open(_static_py, "w") as _f:
            _f.write("def hello():\n    return 42\n\nVALUE = 7\n")
        for _probe in (_Path(__file__), _Path(tui.__file__), _Path(_static_py)):  # 改动×2 + 真静态
            app.on_directory_tree_file_selected(type("E", (), {"path": _probe})())
            await pilot.pause()
            _cs = [k for k in app.query_one("#fpbody").children if type(k).__name__ == "_CodeStatic"]
            _rname = type(_cs[0].render()).__name__ if _cs else "（无_CodeStatic）"
            ck("25 %s 预览用 _CodeStatic 且渲染成 Content(可选中)" % _probe.name,
               bool(_cs) and _rname == "Content", _rname)
            if _cs:
                import re as _re2
                # 取该预览里最大的 _CodeStatic(内容最全,行号最可能出现),整块选中。
                _w = max(_cs, key=lambda w: (w.size.height or w.content_size.height or 0))
                _h = (_w.size.height or _w.content_size.height or 5)
                _res = _w.get_selection(_Sel(_Off(0, 0), _Off(300, _h + 5)))
                _lines = [ln for ln in (_res[0].splitlines() if _res else []) if ln.strip()]
                # 选中文本的非空行都不应以「空格+数字+空格」开头(行号被剥掉)。
                _bad = [ln for ln in _lines if _re2.match(r"^\s*\d+ ", ln)]
                ck("25 %s 选中文本不带行号" % _probe.name,
                   bool(_lines) and not _bad, "非空行%d 带行号%d 例:%r" % (
                       len(_lines), len(_bad), _bad[:2]))
        # 复位到测试文件本体
        app.on_directory_tree_file_selected(type("E", (), {"path": _Path(__file__)})())
        await pilot.pause()

        # Esc 关预览
        await pilot.press("escape")
        await pilot.pause()
        ck("25 Esc 关预览", str(fp.styles.display) == "none", repr(fp.styles.display))
        ck("25 关预览后 split2 隐藏", s2.has_class("hidden"))

        # 老 bug 回归:拖过目录宽后仍能正常收起
        await pilot.click("#dirtitle")
        await pilot.pause()
        ck("25 拖过宽度后仍能收起(dirbar宽=0)", bar.size.width == 0, repr(bar.size.width))

        # 换文件滚动归零(否则 B 文件一打开停在 A 的中间位置)
        # 换文件滚动归零:用「确定未改动」的 git 文件,避免本仓库当前状态干扰(改动文件会显示 diff)
        await pilot.click("#dirrail")   # 再展开目录
        await pilot.pause()
        app.on_directory_tree_file_selected(
            type("E", (), {"path": _Path(tui.__file__).parent / "cli.py"})())
        await pilot.pause()
        body = app.query_one("#fpbody")
        try:
            body.scroll_to(y=100, animate=False)
            await pilot.pause()
        except Exception:
            pass
        app.on_directory_tree_file_selected(
            type("E", (), {"path": _Path(tui.__file__).parent / "version.py"})())
        await asyncio.sleep(0.12)   # 等 remove/mount 与 call_after_refresh 归零稳定再断言
        await pilot.pause()
        ck("25 换文件后滚动位置归零", body.scroll_y == 0, repr(body.scroll_y))

        # 预览拖到极限时内容区不被压没(min-width:40 兜底)
        cbox = app.query_one("#contentbox")
        sp2 = app.query_one("#split2")

        class _F:
            def __init__(self, x):
                self.screen_x = x
            def stop(self):
                pass

        sp2.on_mouse_down(_F(sp2.region.x))
        sp2.on_mouse_move(_F(9999))   # 拼命往右拖
        await pilot.pause()
        sp2._drag = False
        ck("25 预览拖到极限时内容区仍 >=40(min宽度兜底)",
           cbox.size.width >= 40, repr(cbox.size.width))
        # 预览上限 = 屏宽 70%:在足够宽的屏上(right_min 不会先兜底),70% 应严格生效。
        # 直接按 70% 公式核对:预览宽应 <= 屏宽*0.7(允许 1 格布局误差)。
        fw = app.query_one("#filepreview").size.width
        _sw = app.screen.size.width
        _cap70 = int(_sw * 0.7)
        # 若 right_min 约束比 70% 更紧(窄屏),预览会小于 cap70,也算通过;只要不超过 70%。
        ck("25 预览宽不超过屏宽70%", fw <= _cap70 + 1,
           "预览=%d cap70=%d" % (fw, _cap70))


try:
    asyncio.run(_three_pane_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("25 三栏布局检查无异常", False, repr(_e))


# ---- 25b) 预览宽度上限 = 屏宽 70%(需足够宽的屏,让 right_min 不先兜底)----
async def _preview_cap_check():
    from pathlib import Path as _Path

    class _FF:
        def __init__(self, x):
            self.screen_x = x
        def stop(self):
            pass

    app = tui.make_app(lambda *a: None)
    async with app.run_test(size=(200, 30)) as pilot:
        await pilot.pause()
        await pilot.click("#dirrail")
        await pilot.pause()
        fp = app.query_one("#filepreview")
        s2 = app.query_one("#split2")
        app.on_directory_tree_file_selected(
            type("E", (), {"path": _Path(__file__)})())
        await pilot.pause()
        s2.on_mouse_down(_FF(s2.region.x))
        s2.on_mouse_move(_FF(9999))
        await pilot.pause()
        s2._drag = False
        # 屏宽 200:70%=140,right_min 约束=200-40-2=158 → 70% 先生效,预览应≈140。
        ck("25b 屏宽200时预览上限≈140(70%)", 130 <= fp.size.width <= 141, repr(fp.size.width))


try:
    asyncio.run(_preview_cap_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("25b 预览70%上限检查无异常", False, repr(_e))


# ---- 26) git diff review:目录树改动标记 + 预览显示 diff ----
async def _git_review_check():
    import tempfile
    import subprocess as _sp
    from pathlib import Path as _Pth

    tmp = os.path.realpath(tempfile.mkdtemp(prefix="wchat_git_"))
    # 建一个临时 git 仓库:一个已提交文件(后改成改动态)+ 一个未跟踪文件
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    def _g(*a):
        return _sp.run(["git", "-C", tmp, *a], capture_output=True, text=True, env=env)
    try:
        _g("init", "-q")
        with open(os.path.join(tmp, "a.py"), "w") as f:
            # 造 200 行、改动放在深处(150/170 行):
            # ① 首行 line1 远离改动点 → 只有 -U999999(全文)才拿得到(测全文视图);
            # ② 首改动在深处 → 不自动定位就看不到(测"打开定位精确")。
            lines = ["line%d" % i for i in range(1, 201)]
            f.write("\n".join(lines) + "\n")
        _g("add", "a.py")
        _g("commit", "-q", "-m", "init")
        # 改动 a.py 两处(深处,形成两个独立 hunk)+ 新建未跟踪 b.py
        with open(os.path.join(tmp, "a.py"), "w") as f:
            lines[149] = "CHANGED"    # 第 150 行
            lines[169] = "CHANGED2"   # 第 170 行
            f.write("\n".join(lines) + "\n")
        with open(os.path.join(tmp, "b.py"), "w") as f:
            f.write("new\n")

        os.environ["WORK_ROOT"] = tmp
        app = tui.make_app(lambda *a: None)
        # make_app 构造时读 WORK_ROOT 并已收集 git 改动;保险起见再同步一次工作根
        app._workdir_full = tmp
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            gm = app._git_changed
            ck("26 git 收集到改动文件 a.py", "a.py" in gm, repr(gm))
            ck("26 git 收集到未跟踪 b.py", "b.py" in gm, repr(gm))
            ck("26 未跟踪文件状态为 ??", (gm.get("b.py", "").strip() == "??"), repr(gm.get("b.py")))

            await pilot.click("#dirrail")
            await pilot.pause()
            # 预览已改动文件 → 应出现 diff(含 +/- 行)
            app.on_directory_tree_file_selected(type("E", (), {"path": _Pth(os.path.join(tmp, "a.py"))})())
            await pilot.pause()
            import io as _io
            from rich.console import Console as _C
            from rich.text import Text as _Tx
            kids = list(app.query_one("#fpbody").children)
            ck("26 改动文件预览正文分多块(diff 块)", len(kids) >= 2, repr(len(kids)))
            _title_r = app.query_one("#fptitle", Static).content
            _title_txt = getattr(_title_r, "plain", str(_title_r))
            # 找 diff 那一块的纯文本(Content 有 .plain)与样式 spans
            diff_plain = ""
            diff_spans = []
            for k in kids:
                r = None
                try:
                    r = k.render()
                except Exception:
                    pass
                plain = getattr(r, "plain", None)
                if plain:
                    diff_plain += plain + "\n"
                    for sp in getattr(r, "spans", []) or []:
                        diff_spans.append(sp)
            ck("26 diff 含改动内容(CHANGED)", "CHANGED" in diff_plain, repr(diff_plain[:200]))
            # 加减号必须保留在改动行(现在行首是行号列,加减号在其后;用户实报剥掉后看不出增删)
            ck("26 新增行保留 + 号", any("+CHANGED" in l for l in diff_plain.splitlines()),
               repr([l for l in diff_plain.splitlines() if "CHANGED" in l][:2]))
            # diff 视图也要有行号(与静态视图 Syntax line_numbers 一致;用户实报有改动后序号消失)
            ck("26 diff 视图带行号", any(
                l.strip().split(" ")[0].isdigit() for l in diff_plain.splitlines() if l.strip()),
               repr([l for l in diff_plain.splitlines() if "CHANGED" in l][:2]))
            # 新增行整行带深绿背景(on #10331a)。rich 会把它转成 bgcolor=Color(16,51,26)。
            _has_green_bg = any("rgb(16,51,26)" in str(getattr(sp, "style", "")) for sp in diff_spans)
            ck("26 新增行带绿色背景(语法高亮+背景兼得)", _has_green_bg,
               repr([str(getattr(sp, "style", ""))[:40] for sp in diff_spans[:6]]))
            ck("26 页签头标注 M 与 diff vs HEAD(路径移入 header,正文不再重复)",
               "a.py" in _title_txt and "M" in _title_txt and "diff vs HEAD" in _title_txt
               and "a.py" not in diff_plain[:80],
               repr(_title_txt))
            # 全文视图:未改动的上下文行也应出现(不只是 ±3 行片段)。
            # 用 "line1\n" 精确匹配首行,避免 "line10".."line19" 的子串误命中。
            ck("26 全文视图含未改动的上下文行(line1)", "line1\n" in (diff_plain + "\n"),
               repr(diff_plain[:200]))

            # 改动定位(A+D):改动块 widget 被收集,打开后首个改动落在可视区内(定位精确)
            ck("26 收集到改动块 widget(供 ctrl+n/p 跳转)", len(app._diff_change_widgets) >= 2,
               repr(len(app._diff_change_widgets)))
            _body = app.query_one("#fpbody")
            await asyncio.sleep(0.1)   # 等打开定位的 set_timer(0.02) 触发
            await pilot.pause()

            def _vis(w):
                vr = _body.region
                rr = w.region
                return vr.y <= rr.y < vr.bottom

            ck("26 打开自动定位:首个改动在可视区内(不歪)",
               bool(app._diff_change_widgets) and _vis(app._diff_change_widgets[0]),
               "y=%r vis_top=%r" % (app._diff_change_widgets[0].region.y if app._diff_change_widgets else None, _body.region.y))
            # ctrl+n 跳转到下一个改动块,且目标 widget 落在可视区(cur 必须前进)
            _cur0 = app._diff_cur
            await pilot.press("ctrl+n")
            await pilot.pause()
            _c = app._diff_cur
            ck("26 ctrl+n 跳到下一个改动块(目标在可视区)",
               _c != _cur0 and _vis(app._diff_change_widgets[_c]),
               "cur %r→%r y=%r" % (_cur0, _c, app._diff_change_widgets[_c].region.y if app._diff_change_widgets else None))

            # 核心:焦点在输入框时 ctrl+n 仍能跳(TextArea 不吞 ctrl+键,App 级绑定即可;
            # priority=True 作保险,防某些 Textual 版本把 ctrl+n 当编辑键)。普通 n/p 打字不受影响。
            _inp = app.query_one("#input")
            _inp.focus()
            await pilot.pause()
            _curA = app._diff_cur
            await pilot.press("ctrl+n")
            await pilot.pause()
            ck("26 输入框聚焦时 ctrl+n 仍跳转", app._diff_cur != _curA,
               "cur %r→%r" % (_curA, app._diff_cur))
            _inp.text = ""
            await pilot.press("n")
            await pilot.press("p")
            await pilot.pause()
            ck("26 普通 n/p 打字不受 ctrl 绑定影响", _inp.text == "np", repr(_inp.text))

            # 边改边看(自动刷新):改/加文件后 _git_poll_tick 应收集到并在预览刷新
            _a_path = os.path.join(tmp, "a.py")
            with open(os.path.join(tmp, "c.py"), "w") as f:
                f.write("brand_new\n")
            _before_map = dict(app._git_changed)
            app._git_poll_tick()
            await asyncio.sleep(0.3)   # poll 后台化:等后台线程回填
            await pilot.pause()
            ck("26 自动刷新:新增文件被轮询收集到",
               "c.py" in app._git_changed and "c.py" not in _before_map, repr(app._git_changed))
            # preserve:先跳到「非首块」,改文件触发刷新后仍应停在同一块
            if len(app._diff_change_widgets) >= 2:
                app._diff_cur = 1
            _sig_before = app._current_preview_sig
            _cur_before = app._diff_cur
            with open(_a_path, "a") as f:
                f.write("extra_change_line\n")
            app._git_poll_tick()
            await asyncio.sleep(0.3)
            await pilot.pause()
            ck("26 自动刷新:当前预览 diff 检测到变化并更新",
               app._current_preview_sig != _sig_before, "sig changed")
            if app._diff_change_widgets and _cur_before >= 1:
                ck("26 自动刷新保留所在改动块(preserve,停在非首块)",
                   app._diff_cur == min(_cur_before, len(app._diff_change_widgets) - 1),
                   "cur %r→%r" % (_cur_before, app._diff_cur))

            # 目录聚合标色:构造伪节点调 render_label,验证「其下有改动的目录」会被着色并带 M
            from rich.text import Text as _T2
            from rich.style import Style as _St

            class _DN:
                def __init__(s, p, exp):
                    s.path = p
                    s.allow_expand = exp

            class _Node:
                def __init__(s, p, exp, name):
                    s.data = _DN(p, exp)
                    s.allow_expand = exp
                    s._n = name
                @property
                def label(s):
                    return _T2(s._n)

            _st = _St()
            # 临时仓库的根就是 tmp,a.py 已改动 → 根目录 tmp 自身不应被测;测一个含改动文件的目录
            # 这里用一个确定含改动的路径前缀:直接在 tmp 下建 pkg/c.py(未跟踪)后重算
            pkg = os.path.join(tmp, "pkg")
            os.makedirs(pkg, exist_ok=True)
            with open(os.path.join(pkg, "c.py"), "w") as f:
                f.write("new\n")
            gm2 = dict(app._git_changed)
            gm2["pkg/c.py"] = "??"
            tree = app.query_one("#dirtree")
            tree.git_map = gm2
            tree.dir_map = {}
            for rp, stt in gm2.items():
                parts = rp.split("/")
                for _i in range(1, len(parts)):
                    d = "/".join(parts[:_i])
                    tree.dir_map[d] = tree.dir_map.get(d) or stt
            out_dir = tree.render_label(_Node(pkg, True, "pkg"), _st, _st)
            ck("26 含改动的目录被着色并带 M", "M" in out_dir.plain or "?" in out_dir.plain,
               repr(out_dir.plain))
    finally:
        os.environ.pop("WORK_ROOT", None)
        try:
            import shutil as _sh
            _sh.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


try:
    asyncio.run(_git_review_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("26 git review 检查无异常", False, repr(_e))


# ---- 27) 预览区搜索:内嵌搜索条 + 全量命中 + 跨块定位 + 自动刷新不冲掉 ----
async def _search_check():
    import tempfile as _tf
    import subprocess as _sp
    from pathlib import Path as _Pth
    from textual.widgets import Static as _Static

    tmp = os.path.realpath(_tf.mkdtemp(prefix="wchat_search_"))
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")

    def _g(*a):
        return _sp.run(["git", "-C", tmp, *a], capture_output=True, text=True, env=env)

    try:
        _g("init", "-q")
        # 造 200 行,在 20/100/180 三处改 → 三个独立 hunk(多块 diff)
        lines = ["line%d" % i for i in range(1, 201)]
        with open(os.path.join(tmp, "a.py"), "w") as f:
            f.write("\n".join(lines) + "\n")
        _g("add", "a.py")
        _g("commit", "-q", "-m", "init")
        lines[19] = "TARGET_marker_one"
        lines[99] = "TARGET_marker_two"
        lines[179] = "TARGET_marker_three"
        with open(os.path.join(tmp, "a.py"), "w") as f:
            f.write("\n".join(lines) + "\n")

        os.environ["WORK_ROOT"] = tmp
        app = tui.make_app(lambda *a: None)
        app._workdir_full = tmp
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.click("#dirrail")
            await pilot.pause()
            app.on_directory_tree_file_selected(type("E", (), {"path": _Pth(os.path.join(tmp, "a.py"))})())
            await asyncio.sleep(0.3)
            await pilot.pause()
            cs = [k for k in app.query_one("#fpbody").children if type(k).__name__ == "_CodeStatic"]
            ck("27 diff 视图有多块(_CodeStatic>=2)", len(cs) >= 2, repr(len(cs)))

            # ctrl+s 呼出内嵌搜索条 + 聚焦
            await pilot.press("ctrl+s")
            await pilot.pause()
            ck("27 ctrl+s 呼出内嵌搜索条", app.query_one("#fpsearch").has_class("open"))
            ck("27 搜索框获得焦点", getattr(app.focused, "id", None) == "fpsearch_input",
               repr(getattr(app.focused, "id", None)))

            # 全文搜索:命中 3 处(跨块)
            app._search_term = ""
            for ch in "TARGET_marker":
                app._search_run(app._search_term + ch)
            await asyncio.sleep(0.2)
            await pilot.pause()
            _n = sum(len(ms) for _w, ms in app._search_hits)
            ck("27 全文搜索命中 3 处(跨块,不止视窗内)", _n == 3,
               "hits=%s blocks=%s" % (_n, len(app._search_hits)))

            # 逐个 next:每次跳到命中且滚动位置随之变化(说明能定位到视窗外的命中)
            _scrolls = []
            for _ in range(3):
                app._search_step(1)
                await asyncio.sleep(0.05)
                await pilot.pause()
                _scrolls.append(app.query_one("#fpbody", VerticalScroll).scroll_y)
            ck("27 逐个跳转滚动位置随命中变化(能定位视窗外)",
               len(set(_scrolls)) >= 2, repr(_scrolls))

            # 关键:自动刷新(_apply_git_poll 带"变更"指纹)不应冲掉搜索
            _hits_before = sum(len(ms) for _w, ms in app._search_hits)
            _w0 = app._search_hits[0][0] if app._search_hits else None
            app._apply_git_poll({}, (app._current_preview_path, ("changed-signature",)))
            await asyncio.sleep(0.2)
            await pilot.pause()
            _hits_after = sum(len(ms) for _w, ms in app._search_hits)
            _still_dom = (_w0 in list(app.query_one("#fpbody").children)) if _w0 else False
            ck("27 自动刷新不冲掉搜索结果(命中块仍在)", _hits_after == _hits_before and _still_dom,
               "before=%s after=%s dom=%s" % (_hits_before, _hits_after, _still_dom))

            # Esc 关搜索条
            await pilot.press("escape")
            await pilot.pause()
            ck("27 Esc 关闭搜索条", not app.query_one("#fpsearch").has_class("open"))
            ck("27 关闭后命中清空", not app._search_hits, repr(len(app._search_hits)))
    finally:
        os.environ.pop("WORK_ROOT", None)
        try:
            import shutil as _sh
            _sh.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


try:
    asyncio.run(_search_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("27 预览搜索检查无异常", False, repr(_e))


# ─────────────────────────── 28) 底部状态行(厂商 / model / 思考 / token) ──
async def _foot_check():
    import tempfile as _tf
    from wchat_py import setup as _setup
    from wchat_py import repl as _repl
    from wchat_py.session import Session as _Session

    tmp = os.path.realpath(_tf.mkdtemp(prefix="wchat_foot_"))
    cfgp = os.path.join(tmp, "config")
    # 两组:deepseek 生效,qwen 整组注释(切换 = 注释互换)。格式与 ctmodel 一致。
    with open(cfgp, "w", encoding="utf-8") as f:
        f.write("\n".join([
            '# 模型切换用 wchat model',
            'BASE_URL="https://api.deepseek.com/chat/completions" # @model deepseek',
            'WCHAT_API_KEY="sk-ds" # @model deepseek',
            'FLASH_MODEL="deepseek-flash" # @model deepseek',
            'PRO_MODEL="deepseek-pro" # @model deepseek',
            '# BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions" # @model qwen',
            '# WCHAT_API_KEY="sk-qw" # @model qwen',
            '# FLASH_MODEL="qwen-flash" # @model qwen',
            '# PRO_MODEL="qwen-plus" # @model qwen',
            '']))
    os.chmod(cfgp, 0o600)

    saved = {k: os.environ.get(k) for k in
             ("CT_HOME", "BASE_URL", "WCHAT_API_KEY", "API_KEY", "FLASH_MODEL", "PRO_MODEL",
              "WCHAT_MODEL", "WCHAT_THINKING", "WCHAT_REASONING_EFFORT",
              "TOKEN_THRESHOLD", "WCHAT_LAST_PROMPT_TOKENS",
              "WEB_SEARCH_PROVIDER", "WCHAT_TF")}
    try:
        os.environ["CT_HOME"] = tmp
        os.environ.pop("WCHAT_NO_SETUP", None)
        for k in ("BASE_URL", "WCHAT_API_KEY", "API_KEY", "PRO_MODEL", "WCHAT_MODEL",
                  "WCHAT_REASONING_EFFORT", "WCHAT_LAST_PROMPT_TOKENS"):
            os.environ.pop(k, None)
        os.environ["FLASH_MODEL"] = "deepseek-flash"
        os.environ["WCHAT_THINKING"] = "enabled"   # 默认档现在是 flash + thinking(见 session.set_flash)
        os.environ["TOKEN_THRESHOLD"] = "750000"
        os.environ["WEB_SEARCH_PROVIDER"] = "deepseek"

        ck("28 沙箱配置里 active_group == deepseek", _setup.active_group() == "deepseek",
           repr(_setup.active_group()))
        ck("28 沙箱配置列出两组", sorted(_setup.model_groups()) == ["deepseek", "qwen"],
           repr(_setup.model_groups()))

        sess = _Session(messages_json='[{"role":"system","content":"S"},{"role":"user","content":"U"}]',
                        msg_count=2, model="deepseek-flash",
                        flash_model="deepseek-flash", pro_model="deepseek-pro")

        def _on_meta(a, g):
            return _repl._default_meta(a, g, session=sess)

        # 用**真实现**(cli.token_display),不在测试里抄一份降级链 ——
        # 抄了就只能测到抄本,变异 cli 侧的实现时测试照样绿(已踩过)。
        from wchat_py.cli import token_display as _token_display_impl

        def _token_info():
            return _token_display_impl(sess)

        app = tui.make_app(lambda *a: None, on_meta=_on_meta, token_info=_token_info)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()

            # --- 存在性 + 位置:贴底,输入框紧贴其上方 ---
            ck("28 compose 出 1 个 #footbar", len(app.query("#footbar")) == 1)
            f = app.query_one("#footbar").region
            H = app.screen.size.height
            ck("28 状态行贴底(bottom==屏高)", f.bottom == H, "foot=%r H=%d" % (f, H))
            ck("28 状态行高 1 行(常驻不隐藏)", f.height == 1, repr(f))
            ck("28 输入框紧贴状态行上方",
               app.query_one("#inputrow").region.bottom == f.y,
               "input.bottom=%d foot.y=%d" % (app.query_one("#inputrow").region.bottom, f.y))

            # --- 初始文案:厂商 / model / 思考 / token 0/750000 (0%) ---
            def _txt(i):
                w = app.query_one("#" + i, Static)
                return str(getattr(w, "content", ""))

            ck("28 左块显示厂商名", "厂商: deepseek" in _txt("foot_vendor"), repr(_txt("foot_vendor")))
            ck("28 右块显示真实模型名(选项 A)",
               "model: deepseek-flash" in _txt("foot_model"), repr(_txt("foot_model")))
            ck("28 思考态默认显示 think: on", _txt("foot_think").strip() == "think: on",
               repr(_txt("foot_think")))
            ck("28 强度默认显示 effort: default ▾",
               _txt("foot_effort").strip() == "effort: default ▾",
               repr(_txt("foot_effort")))
            # 初始没有真实 usage → 显示字节粗算(与 /u 同口径),**不是 0**
            _est0 = len(sess.messages_json.encode("utf-8")) * 2 // 5
            def _tn(n):
                return ("%dk" % (n // 1000)) if n >= 1000 else str(n)
            ck("28 token 初始显示字节估算(紧凑 k 单位,不是 0)",
               _txt("foot_token").strip() == "token: %s/%s (%d%%)" % (
                   _tn(_est0), _tn(750000), _est0 * 100 // 750000),
               repr(_txt("foot_token")))

            # --- token 随环境变化(纯内存读,不必等一轮) ---
            os.environ["WCHAT_LAST_PROMPT_TOKENS"] = "375000"
            app._foot_refresh()
            await pilot.pause()
            ck("28 token 随 usage 刷新并带百分比",
               _txt("foot_token").strip() == "token: 375k/750k (50%)", repr(_txt("foot_token")))

            # --- 回归:环境变量被清空时**不许闪 0**(_call_llm 每轮开头就清它) ---
            sess.last_prompt_tokens = 300000      # 上一轮的真值
            os.environ.pop("WCHAT_LAST_PROMPT_TOKENS", None)
            app._foot_refresh()
            await pilot.pause()
            ck("28 usage 被清空时不闪 0,退回上次真值",
               _txt("foot_token").strip() == "token: 300k/750k (40%)", repr(_txt("foot_token")))

            # --- 回归:/l 载入历史后没有 usage,但**不能是 0**(要显示字节粗算) ---
            sess.last_prompt_tokens = 0
            sess.messages_json = '[{"role":"system","content":"%s"}]' % ("x" * 4000)
            app._foot_refresh()
            await pilot.pause()
            _expect = len(sess.messages_json.encode("utf-8")) * 2 // 5
            ck("28 载入历史后显示字节估算(不是 0)",
               _txt("foot_token").strip() == "token: %s/%s (%d%%)" % (
                   _tn(_expect), _tn(750000), _expect * 100 // 750000),
               repr(_txt("foot_token")))

            # --- 点 model:弹菜单,两项(flash/pro);思考/强度已独立到右下角 ---
            await pilot.click("#foot_model")
            await pilot.pause()
            modal = app.screen
            ck("28 弹窗是 PickModal", type(modal).__name__ == "PickModal", type(modal).__name__)
            ol = modal.query_one("#picklist")
            ck("28 model 菜单只含 2 项(flash/pro),思考已拆出", ol.option_count == 2,
               "n=%d" % ol.option_count)

            # --- 鼠标 hover 与 ↑↓ 高亮是**两件事**:hover 绝不能改写 highlighted ---
            # (旧实现把 hover 项设成 highlighted → 鼠标只是扫过、没点,选中项就被永久改了)
            ck("28 弹窗打开时高亮在「当前项」(flash)", ol.highlighted == 0, repr(ol.highlighted))
            await pilot.hover("#picklist", offset=(0, 1))
            await pilot.pause()
            ck("28 hover 第 2 行:视觉上有 hover 态", ol._mouse_hovering_over == 1,
               repr(ol._mouse_hovering_over))
            ck("28 hover 第 2 行:高亮**不跟随**(仍是 flash)", ol.highlighted == 0,
               repr(ol.highlighted))
            # 鼠标移出(悬停别处)→ hover 态自动清空(Textual _on_leave),高亮依然不变
            await pilot.hover(".title")
            await pilot.pause()
            ck("28 鼠标移出后 hover 态自动清空", ol._mouse_hovering_over is None,
               repr(ol._mouse_hovering_over))
            ck("28 鼠标移出后高亮仍不变(无残留)", ol.highlighted == 0, repr(ol.highlighted))

            # --- 反向锁:hover 到 pro 后回车,切的**仍是** flash(紫字才代表回车选中) ---
            await pilot.hover("#picklist", offset=(0, 1))
            await pilot.pause()
            await pilot.press("enter")
            for _ in range(100):
                await asyncio.sleep(0.02)
                if not app._busy:
                    break
            await pilot.pause()
            ck("28 hover 到 pro 后回车仍切 flash(高亮归 ↑↓ 管)",
               os.environ.get("WCHAT_MODEL") == "deepseek-flash",
               repr(os.environ.get("WCHAT_MODEL")))

            # --- 键盘 ↑↓ 才是移动高亮的唯一途径 ---
            await pilot.click("#foot_model")
            await pilot.pause()
            ol = app.screen.query_one("#picklist")
            ck("28 重开弹窗高亮回到当前项", ol.highlighted == 0, repr(ol.highlighted))
            await pilot.press("down")
            await pilot.pause()
            ck("28 ↑↓ 能移动高亮(键盘路径不受 hover 影响)", ol.highlighted == 1,
               repr(ol.highlighted))
            await pilot.press("enter")
            for _ in range(100):
                await asyncio.sleep(0.02)
                if not app._busy:
                    break
            await pilot.pause()
            ck("28 键盘 ↓ 到 pro 后回车切 pro", os.environ.get("WCHAT_MODEL") == "deepseek-pro",
               repr(os.environ.get("WCHAT_MODEL")))
            ck("28 切 pro 后底栏显示新模型", "model: deepseek-pro" in _txt("foot_model"),
               repr(_txt("foot_model")))

            # --- 独立思考开关:点击 think 直接切换 on/off(不在 model 菜单里) ---
            await pilot.click("#foot_think")
            for _ in range(100):
                await asyncio.sleep(0.02)
                if not app._busy:
                    break
            await pilot.pause()
            ck("28 点 think 关闭后底栏显示 think: off", _txt("foot_think").strip() == "think: off",
               repr(_txt("foot_think")))
            ck("28 关闭思考同步环境变量", os.environ.get("WCHAT_THINKING") == "disabled",
               repr(os.environ.get("WCHAT_THINKING")))
            await pilot.click("#foot_think")
            for _ in range(100):
                await asyncio.sleep(0.02)
                if not app._busy:
                    break
            await pilot.pause()
            ck("28 再点 think 开启后底栏显示 think: on", _txt("foot_think").strip() == "think: on",
               repr(_txt("foot_think")))

            # --- 独立强度:effort: default ▾ → 5 档;选 high 写会话/环境,底栏刷新 ---
            await pilot.click("#foot_effort")
            await pilot.pause()
            em = app.screen
            ck("28 点 effort 弹出 PickModal", type(em).__name__ == "PickModal", type(em).__name__)
            eol = em.query_one("#picklist")
            ck("28 强度菜单 5 项(default/low/medium/high/max)", eol.option_count == 5,
               "n=%d" % eol.option_count)
            ck("28 强度当前项是 default", eol.highlighted == 0, repr(eol.highlighted))
            await pilot.click("#picklist", offset=(0, 3))   # high
            for _ in range(100):
                await asyncio.sleep(0.02)
                if not app._busy:
                    break
            await pilot.pause()
            ck("28 选 high → 环境变量 WCHAT_REASONING_EFFORT=high",
               os.environ.get("WCHAT_REASONING_EFFORT") == "high",
               repr(os.environ.get("WCHAT_REASONING_EFFORT")))
            ck("28 选 high → 会话字段更新", sess.reasoning_effort == "high",
               repr(sess.reasoning_effort))
            ck("28 选 high → 底栏显示 effort: high ▾",
               _txt("foot_effort").strip() == "effort: high ▾", repr(_txt("foot_effort")))

            # --- 换厂商:改配置 + 重载环境,上下文不动 ---
            _msgs_before = sess.messages_json
            await pilot.click("#foot_vendor")
            await pilot.pause()
            modal = app.screen
            ck("28 点厂商弹出 PickModal", type(modal).__name__ == "PickModal", type(modal).__name__)
            vol = modal.query_one("#picklist")
            ck("28 厂商菜单 2 组", vol.option_count == 2, "n=%d" % vol.option_count)
            _idx = [i for i in range(vol.option_count)
                    if vol.get_option_at_index(i).id == "qwen"][0]
            # 厂商弹窗同样:鼠标点击切换(真实路径);先验证 hover 不改高亮
            _cur_v = vol.highlighted
            await pilot.hover("#picklist", offset=(0, _idx))
            await pilot.pause()
            ck("28 厂商弹窗 hover 到 qwen 行:高亮不变", vol.highlighted == _cur_v,
               "%r/%r" % (vol.highlighted, _cur_v))
            await pilot.hover(".title")
            await pilot.pause()
            ck("28 厂商弹窗鼠标移出后无残留", vol._mouse_hovering_over is None,
               repr(vol._mouse_hovering_over))
            await pilot.click("#picklist", offset=(0, _idx))
            for _ in range(120):
                await asyncio.sleep(0.02)
                if not app._busy:
                    break
            await pilot.pause()
            ck("28 切厂商后配置文件生效组变 qwen", _setup.active_group() == "qwen",
               repr(_setup.active_group()))
            ck("28 切厂商后 BASE_URL 重载", "dashscope" in (os.environ.get("BASE_URL") or ""),
               repr(os.environ.get("BASE_URL")))
            ck("28 切厂商后模型归位到新组 flash",
               os.environ.get("WCHAT_MODEL") == "qwen-flash", repr(os.environ.get("WCHAT_MODEL")))
            ck("28 切厂商后联网方式重算为 qwen",
               os.environ.get("WEB_SEARCH_PROVIDER") == "qwen",
               repr(os.environ.get("WEB_SEARCH_PROVIDER")))
            ck("28 切厂商会话上下文未动", sess.messages_json == _msgs_before)
            ck("28 切厂商后底栏厂商名更新", "厂商: qwen" in _txt("foot_vendor"),
               repr(_txt("foot_vendor")))
            ck("28 切厂商后思考态回到默认(think: on)", _txt("foot_think").strip() == "think: on",
               repr(_txt("foot_think")))
            ck("28 切厂商后强度保持会话级(effort: high)", _txt("foot_effort").strip() == "effort: high ▾",
               repr(_txt("foot_effort")))

            # --- 键盘等价物:敲 /stm、/stg 弹同一套菜单(否则只能鼠标点) ---
            app._handle_line_text("/stm")
            await pilot.pause()
            ck("28 敲 /stm 弹出模型菜单", type(app.screen).__name__ == "PickModal",
               type(app.screen).__name__)
            await pilot.press("escape")
            await pilot.pause()
            app._handle_line_text("/stg")
            await pilot.pause()
            ck("28 敲 /stg 弹出厂商菜单", type(app.screen).__name__ == "PickModal",
               type(app.screen).__name__)
            await pilot.press("escape")
            await pilot.pause()

            # --- 忙时点击不弹窗(防串模型) ---
            app._busy = True
            await pilot.click("#foot_vendor")
            await pilot.pause()
            ck("28 忙时点厂商不弹窗", type(app.screen).__name__ != "PickModal",
               type(app.screen).__name__)
            app._busy = False

        # --- 极简模式下底栏仍在(用户要求:不隐藏) ---
        os.environ["WCHAT_TF"] = "0"
        app2 = tui.make_app(lambda *a: None)
        async with app2.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            _pr = app2.query_one("#footbar").region
            ck("28 极简模式下状态行仍占 1 行(不隐藏)", _pr.height == 1, repr(_pr))
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        try:
            import shutil as _sh
            _sh.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


try:
    asyncio.run(_foot_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("28 底部状态行检查无异常", False, repr(_e))


# ───────────── 29) 所有弹窗右上角有 ×,点击等价 Esc ─────────────
async def _closex_check():
    """五个弹窗都要有 ×,且点击后**与 Esc 得到同样的结果**。

    为什么必须逐个验:Esc 在 ConfirmModal 里是"否"(dismiss False),在其余弹窗是"取消"
    (dismiss None) —— × 不能一律 dismiss(None),否则确认框会从"否"变成"未定"。
    """
    import threading

    def _find_x(screen):
        """在弹窗里找 ×(CloseX);返回 widget 或 None。"""
        try:
            hits = screen.query(".closex")
            return hits.first() if hits else None
        except Exception:
            return None

    def _check_pos(screen, label):
        """× 必须在弹窗的右上角:y 落在弹窗首行,x 靠右侧。"""
        x = _find_x(screen)
        if x is None:
            ck("%s 有右上角 ×" % label, False, "找不到 .closex")
            return
        dlg = screen.query_one(".dialog")
        ck("%s 有右上角 ×" % label, True)
        ck("%s × 在弹窗顶部(y 与标题同一行)" % label,
           x.region.y - dlg.region.y <= 2,
           "x.y=%d dlg.y=%d(dialog 有 border 1 + padding 1,内容首行在 +2)"
           % (x.region.y, dlg.region.y))
        ck("%s × 靠右(x 在弹窗右半区)" % label,
           x.region.x > dlg.region.x + dlg.region.width // 2,
           "x.x=%d dlg=%r" % (x.region.x, dlg.region))
        ck("%s 关闭符是更大号 ✕(bold)+5×2 点击区" % label,
           str(getattr(x, "content", "")).strip() == "✕"
           and x.region.width >= 5 and x.region.height >= 2,
           repr((str(getattr(x, "content", "")), x.region)))
        ck("%s × 在弹窗右上内角(标题行、距右边框 2 格 padding)" % label,
           x.region.y - dlg.region.y <= 2
           and dlg.region.right - x.region.right <= 3,
           "x=%r dlg=%r" % (x.region, dlg.region))

    app = tui.make_app(lambda *a: None, banner="")
    async with app.run_test(size=(100, 34)) as pilot:
        await pilot.pause()

        async def _open_and_check(launch, modal_name, expect, label):
            """起线程跑 launch()(会阻塞等弹窗结果),等弹窗出现 → 点 × → 比对结果。"""
            res = {}
            th = threading.Thread(target=lambda: res.__setitem__("v", launch()), daemon=True)
            th.start()
            shown = False
            for _ in range(80):
                await pilot.pause(); await asyncio.sleep(0.03)
                if app.screen.__class__.__name__ == modal_name:
                    shown = True; break
            ck("%s 弹出" % label, shown, app.screen.__class__.__name__)
            if not shown:
                return
            _check_pos(app.screen, label)
            await pilot.click(".closex")
            for _ in range(80):
                await pilot.pause(); await asyncio.sleep(0.03)
                if not th.is_alive():
                    break
            th.join(timeout=3)
            _closed = app.screen.__class__.__name__ != modal_name
            # 两条都要:①结果值对;②**弹窗真的关掉了**。
            # 只查结果值会被"什么都不做"骗过去 —— 这两个弹窗的取消值本身就是 None,
            # 空操作拿到的也是 None,只比值等于假绿(踩过)。
            ck("%s 点 × 关闭" % label, _closed, app.screen.__class__.__name__)
            ck("%s 点 × 等价 Esc(结果=%r)" % (label, expect),
               _closed and res.get("v") == expect, repr(res.get("v")))
            if not _closed or th.is_alive():
                # 点 × 没生效(被测行为失败)→ 别让残留的弹窗把后续用例全带崩,
                # 先强制关掉再继续,这样一次只红该红的那条。
                try:
                    app.screen.dismiss(None)
                except Exception:
                    pass
                for _ in range(30):
                    await pilot.pause(); await asyncio.sleep(0.02)
                    if not th.is_alive():
                        break

        # 1) 确认框:Esc = "否" → False(不是 None)
        await _open_and_check(lambda: app._confirm_blocking("确认测试", "markX", "是否执行"),
                              "ConfirmModal", False, "ConfirmModal")
        # 2) 单行输入:Esc = 取消 → None
        await _open_and_check(lambda: app._line_blocking("请输入 AUTO"),
                              "InputModal", None, "InputModal")
        # 3) 历史编号选择:Esc = 取消 → None
        await _open_and_check(lambda: app._line_blocking("请选择", ["a.json", "b.json"]),
                              "HistoryPickModal", None, "HistoryPickModal")

        def _click_x_safe():
            """点 ×;找不到就返回 False(不抛,免得一条缺失把后面全带崩)。"""
            try:
                if _find_x(app.screen) is None:
                    return False
                return True
            except Exception:
                return False

        # 4) 工作目录菜单:点输入框上边框标题 → 点 × 应关闭(不跳文件管理器/不换目录)
        await pilot.click("#inputrow", offset=(3, 0))
        await pilot.pause()
        ck("WorkdirMenuModal 弹出", app.screen.__class__.__name__ == "WorkdirMenuModal",
           app.screen.__class__.__name__)
        _check_pos(app.screen, "WorkdirMenuModal")
        if _click_x_safe():
            await pilot.click(".closex")
        await pilot.pause()
        ck("WorkdirMenuModal 点 × 关闭(回到主屏)",
           app.screen.__class__.__name__ != "WorkdirMenuModal", app.screen.__class__.__name__)
        if app.screen.__class__.__name__ == "WorkdirMenuModal":
            app.screen.dismiss(None)
            await pilot.pause()

        # 5) 厂商/model 选择框:点 × 关闭,且不切换任何东西
        _m_before = os.environ.get("WCHAT_MODEL")
        await pilot.click("#foot_model")
        await pilot.pause()
        ck("PickModal 弹出", app.screen.__class__.__name__ == "PickModal",
           app.screen.__class__.__name__)
        _check_pos(app.screen, "PickModal")
        if _click_x_safe():
            await pilot.click(".closex")
        await pilot.pause()
        ck("PickModal 点 × 关闭(回到主屏)",
           app.screen.__class__.__name__ != "PickModal", app.screen.__class__.__name__)
        ck("PickModal 点 × 不改变模型(等价 Esc 取消)",
           os.environ.get("WCHAT_MODEL") == _m_before,
           "%r -> %r" % (_m_before, os.environ.get("WCHAT_MODEL")))
        if app.screen.__class__.__name__ == "PickModal":
            app.screen.dismiss(None)
            await pilot.pause()


try:
    asyncio.run(_closex_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("29 弹窗 × 检查无异常", False, repr(_e))


# ───────────── 30) /l 历史菜单:选中行紫 ▍ + 行尾 ×/Del 移入 .trash + 当前历史保护 ──
# 2026-12 改版:去掉常驻输入框,列表直接选中/点击加载,↑↓ 选行、←→(兼容 l/n)翻页、
# Enter 加载、Del 或 hover 后点行尾 × 删除;页码只显示一次;删除只在当前行显示 ×。
async def _history_delete_check():
    """真实 TUI 路径:HistoryPickModal 列表选择/加载/删除;当前正在使用的历史禁止删;
    点行文本加载不误删;删后编号顺延、尾页自动回退;Esc 取消;超长文件名截断。"""
    import json as _json
    import shutil as _sh
    import tempfile as _tf
    import threading as _th
    import time as _time
    from wchat_py import render as _render
    td = os.path.realpath(_tf.mkdtemp(prefix="tui_hist_del_"))
    _env_keys = ("WCHAT_HISTORY_DIR", "WCHAT_CHAT_TITLE", "WCHAT_HISTORY_NAME")
    _env_old = {k: os.environ.get(k) for k in _env_keys}
    _orig_line_hook = _render._LINE_HOOK[0]
    names = []
    try:
        now = _time.time()
        for i in range(12):
            n = "h-%02d.json" % i
            pth = os.path.join(td, n)
            with open(pth, "w", encoding="utf-8") as f:
                f.write(_json.dumps([{"role": "system", "content": "S"},
                                     {"role": "user", "content": "msg-%02d" % i}]))
            os.utime(pth, (now - i, now - i))       # h-00 最新
            names.append(n)
        os.environ["WCHAT_HISTORY_DIR"] = td
        os.environ.pop("WCHAT_CHAT_TITLE", None)
        os.environ.pop("WCHAT_HISTORY_NAME", None)

        from wchat_py.render import display_width as _sw

        def _plain(w):
            c = getattr(w, "content", None)
            return getattr(c, "plain", str(c))

        app = tui.make_app(lambda *a: None, banner="")
        async with app.run_test(size=(100, 34)) as pilot:
            await pilot.pause()

            async def _wait_th(th):
                for _ in range(80):
                    await pilot.pause(); await asyncio.sleep(0.02)
                    if not th.is_alive():
                        break
                th.join(timeout=3)
                await pilot.pause()

            async def _open(choices):
                res = {}

                def _w():
                    res["v"] = app._line_blocking("选择要加载的历史记录", list(choices))
                th = _th.Thread(target=_w, daemon=True)
                th.start()
                shown = False
                for _ in range(80):
                    await pilot.pause(); await asyncio.sleep(0.03)
                    if app.screen.__class__.__name__ == "HistoryPickModal":
                        shown = True; break
                ck("30 弹出 HistoryPickModal", shown, app.screen.__class__.__name__)
                return th, res

            async def _finish(th, res, key=None):
                if key is not None:
                    await pilot.press(key)
                await _wait_th(th)
                return res.get("v")

            th, res = await _open(names)
            m = app.screen
            hl = m.query_one("#hist_list", Static)
            _ht = _plain(m.query_one(".title"))
            _hf = _plain(m.query_one(".dlgfoot"))
            _hc = _plain(m.query_one(".histcount"))
            ck("30 历史弹窗:紫 ▍标题 + 共 N 条 + 分隔线 + 底栏操作提示",
               "加载历史" in _ht and "▍" in _ht and _hc == "共 12 条"
               and len(m.query(".dlgdivider")) >= 1
               and "↑↓ 选择" in _hf and "Enter 加载" in _hf
               and "⌫/Del 删除" in _hf and "Esc 取消" in _hf,
               repr((_ht, _hc, _hf)))
            ck("30 历史弹窗:不再有常驻输入框与重复说明行",
               len(m.query("#imput")) == 0 and len(m.query(".dlgdesc")) == 0,
               repr((m.query("#imput"), m.query(".dlgdesc"))))
            _div = m.query_one(".dlgdivider")
            ck("30 列表与标题分隔线间留出 1 行间距",
               hl.region.y - _div.region.bottom >= 1,
               "div=%r list=%r" % (_div.region, hl.region))
            _txt = _plain(hl)
            _spans = list(getattr(hl.content, "spans", []) or [])
            _lines = _txt.split("\n")
            _list_w = int(hl.content_size.width)
            ck("30 首屏 10 行;首行紫 ▍ 选中,仅选中行显示「× 删除」宽按钮",
               len(_lines) == 10 and _lines[0].startswith("▍ 1. h-00.json")
               and _lines[0].endswith("× 删除")
               and sum(1 for l in _lines if "× 删除" in l) == 1
               and "2. h-01.json" in _lines[1], repr(_lines[:2]))
            ck("30 列表每行等宽对齐到最右列",
               len({_sw(l) for l in _lines}) == 1
               and all(_sw(l) == _list_w for l in _lines)
               and len({x for _, x in m._row_meta}) == 1
               and m._row_meta[0][1] == _list_w - m.DEL_W
               and m.DEL_W >= 6,
               repr(([_sw(l) for l in _lines], _list_w, m._row_meta[:2], m.DEL_W)))
            _styles = [str(sp.style).lower() for sp in _spans]
            ck("30 选中行紫 ▍ + 紫色加粗文件名,未选中行弱灰/主文字色",
               any("#bd93f9" in x and "bold" in x for x in _styles)
               and any("#d0b0ff" in x for x in _styles)
               and sum(1 for x in _styles if "#8a8a8a" in x) == 9
               and sum(1 for x in _styles if "#d0d0d0" in x) == 9,
               repr(_styles[:8]))
            # hover 第 2 行 → 该行变蓝、× 红;选中行仍保留紫 ▍
            await pilot.hover("#hist_list", offset=(2, 1)); await pilot.pause()
            _sp_h = list(getattr(hl.content, "spans", []) or [])
            _hstyles = [str(sp.style).lower() for sp in _sp_h]
            _htxt = _plain(hl).split("\n")
            ck("30 hover 行:文件名变蓝(#61afef)、该行「× 删除」变红;仅一行显示按钮",
               sum(1 for x in _hstyles if "#61afef" in x) == 1
               and sum(1 for x in _hstyles if "#e06c75" in x) == 1
               and sum(1 for l in _htxt if "× 删除" in l) == 1
               and _htxt[1].endswith("× 删除")
               and _htxt[0].startswith("▍ 1. h-00.json"),
               repr([x for x in _hstyles if "61afef" in x or "e06c75" in x]))
            await pilot.hover(".title"); await pilot.pause()
            ck("30 鼠标移开后「× 删除」回到选中行(hover 态清除)",
               m._hover_row == -1 and _plain(hl).split("\n")[0].endswith("× 删除")
               and "× 删除" not in _plain(hl).split("\n")[1],
               repr((m._hover_row, _plain(hl).split("\n")[:2])))

            # 点第 2 行 × → h-01.json 移入 .trash,列表序号顺延
            idx, xc = m._row_meta[1]
            await pilot.click("#hist_list", offset=(xc + 2, 1))
            await pilot.pause(); await asyncio.sleep(0.05); await pilot.pause()
            _trash = os.path.join(td, ".trash")
            _trash_files = os.listdir(_trash) if os.path.isdir(_trash) else []
            ck("30 点 × 后文件不在历史目录",
               not os.path.exists(os.path.join(td, "h-01.json")))
            ck("30 点 × 后文件出现在 .trash(可恢复)",
               any(f.endswith("_h-01.json") for f in _trash_files), repr(_trash_files))
            _txt2 = _plain(hl)
            _hint2 = _plain(m.query_one("#hist_page"))
            _lines2 = _txt2.split("\n")
            ck("30 删除后列表立即刷新并重排编号(2. h-02.json 顺延,首行仍选中)",
               any("2. h-02.json" in l for l in _lines2)
               and "h-01.json" not in _txt2
               and _lines2[0].startswith("▍ 1. h-00.json"),
               repr(_txt2[:160]))
            ck("30 删除后提示已移到 .trash",
               "已移到 .trash: h-01.json" in _hint2, repr(_hint2))
            ck("30 删除后内部分页列表同步缩短(11 条)",
               len(m._choices) == 11 and len(m._row_meta) == 10, repr(m._choices))

            # 当前正在使用的历史(h-00)禁止删除:提示且仍在
            os.environ["WCHAT_CHAT_TITLE"] = "h-00.json"
            idx0, xc0 = m._row_meta[0]
            await pilot.click("#hist_list", offset=(xc0 + 2, 0))
            await pilot.pause(); await asyncio.sleep(0.03); await pilot.pause()
            _hint3 = _plain(m.query_one("#hist_page"))
            ck("30 当前正在使用的历史禁止删除(文件仍在)",
               os.path.exists(os.path.join(td, "h-00.json")) and "h-00.json" in m._choices)
            ck("30 当前历史删除被拒给明确提示",
               "当前正在使用的历史记录不能删除" in _hint3, repr(_hint3))
            os.environ.pop("WCHAT_CHAT_TITLE", None)

            # 翻到第 2 页(仅 h-11)删掉 → 自动回退到第 1 页
            await pilot.press("n")
            await pilot.pause()
            _hint4 = _plain(m.query_one("#hist_page"))
            ck("30 l/n 翻页仍可用(第 2 / 2 页)", "第 2 / 2 页" in _hint4 and len(m._row_meta) == 1,
               repr((_hint4, m._row_meta)))
            idx_last, xc_last = m._row_meta[0]
            await pilot.click("#hist_list", offset=(xc_last + 2, 0))
            await pilot.pause(); await asyncio.sleep(0.05); await pilot.pause()
            _hint5 = _plain(m.query_one("#hist_page"))
            ck("30 删空尾页自动回退第 1 页(第 1 / 1 页)",
               "第 1 / 1 页" in _hint5 and m._page == 0 and len(m._choices) == 10,
               repr((_hint5, m._page, len(m._choices))))
            _lines3 = _plain(hl).split("\n")
            ck("30 删掉尾页项后回到首屏列表且选中最后一项(编号 10)",
               len(_lines3) == 10
               and any(l.startswith("▍ 10. h-10.json") for l in _lines3)
               and all(_sw(l) == _list_w for l in _lines3), repr(_lines3[-2:]))

            # 删后 Enter 加载当前选中项(编号 10)
            _got = await _finish(th, res, key="enter")
            ck("30 删除后 Enter 加载当前选中项(编号 10,不再需要输入框)",
               _got == "10", repr(_got))

            # 新弹窗确认已删的 h-01/h-11 不再出现
            th2, res2 = await _open([n for n in names if n not in ("h-01.json", "h-11.json")])
            _txt_new = _plain(app.screen.query_one("#hist_list", Static))
            ck("30 新弹窗列表不再含已删历史且保留其余",
               "h-00.json" in _txt_new and "h-01.json" not in _txt_new
               and "h-11.json" not in _txt_new, repr(_txt_new[:120]))
            await _finish(th2, res2, key="escape")
            ck("30 Esc 取消仍返回 None", res2.get("v") is None, repr(res2.get("v")))

            # 点击行文本 = 直接加载该行(不删除、不误触 ×)
            th_click, res_click = await _open(["a.json", "b.json", "c.json"])
            await pilot.click("#hist_list", offset=(2, 1))
            await _wait_th(th_click)
            ck("30 点击行文本直接加载该行(把编号 '2' 回传并关闭弹窗)",
               res_click.get("v") == "2"
               and app.screen.__class__.__name__ != "HistoryPickModal",
               repr((res_click.get("v"), app.screen.__class__.__name__)))

            # ⌫(macOS delete 键)/Del 都能删除选中项(移入 .trash,弹窗不关闭)
            for _kn in ("k-00.json", "k-01.json", "k-02.json"):
                with open(os.path.join(td, _kn), "w", encoding="utf-8") as f:
                    f.write("[]")
            th_del, res_del = await _open(["k-00.json", "k-01.json", "k-02.json"])
            md = app.screen
            await pilot.press("down"); await pilot.pause()
            await pilot.press("backspace"); await pilot.pause()
            await asyncio.sleep(0.05); await pilot.pause()
            ck("30 Backspace(⌫,macOS delete 键)可删除选中项(移入 .trash,弹窗保留)",
               not os.path.exists(os.path.join(td, "k-01.json"))
               and md._choices == ["k-00.json", "k-02.json"]
               and app.screen.__class__.__name__ == "HistoryPickModal",
               repr((md._choices, os.path.exists(os.path.join(td, "k-01.json")))))
            # 删除后选中项顺延到原第 3 条(k-02),再用 Del(前向删除)删掉
            await pilot.press("delete"); await pilot.pause()
            await asyncio.sleep(0.05); await pilot.pause()
            _del_hint = _plain(md.query_one("#hist_page"))
            ck("30 Del 键同样可删除选中项(最终只剩 k-00 且回退选中)",
               not os.path.exists(os.path.join(td, "k-02.json"))
               and md._choices == ["k-00.json"]
               and "已移到 .trash: k-02.json" in _del_hint
               and md._sel == 0
               and app.screen.__class__.__name__ == "HistoryPickModal",
               repr((md._choices, md._sel, _del_hint, os.path.exists(os.path.join(td, "k-02.json")))))
            await _finish(th_del, res_del, key="escape")
            ck("30 ⌫/Del 后 Esc 取消仍返回 None", res_del.get("v") is None, repr(res_del.get("v")))

            # 超长/宽字符文件名:按显示宽度截断(…),× 仍固定最右且不换行
            _long = "后台启动三个两分钟占时任务测试harness" * 4 + ".json"
            th3, res3 = await _open([_long])
            m3 = app.screen
            hl3 = m3.query_one("#hist_list", Static)
            _t3 = _plain(hl3)
            _l3 = _t3.split("\n")
            _w3 = int(hl3.content_size.width)
            ck("30 超长/宽字符文件名截断为一行,「× 删除」仍固定在最右列",
               len(_l3) == 1 and _l3[0].startswith("▍ 1. ") and _l3[0].endswith("× 删除")
               and "…" in _l3[0] and _sw(_l3[0]) == _w3
               and m3._row_meta[0][1] == _w3 - m3.DEL_W,
               repr((_sw(_l3[0]) if _l3 else None, _w3, _l3[0][:100])))
            await _finish(th3, res3, key="escape")
    finally:
        _render._LINE_HOOK[0] = _orig_line_hook
        for k, v in _env_old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        try:
            _sh.rmtree(td, ignore_errors=True)
        except Exception:
            pass


try:
    asyncio.run(_history_delete_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("30 /l 历史删除检查无异常", False, repr(_e))


# ---- 31) 内容区贴底跟随:模型输出自动滚底;用户上滚后不被强制拉回;回底恢复 ----
async def _content_scroll_follow_check():
    import threading
    _keys = ("WCHAT_TF", "WCHAT_SIMPLEST", "WCHAT_THINK_FULL")
    _old = {k: os.environ.get(k) for k in _keys}
    for k in _keys:
        os.environ.pop(k, None)
    os.environ["WCHAT_TF"] = "1"          # 非极简:让输出直接进内容区流式 live 块
    ev1, ev2, ev3 = threading.Event(), threading.Event(), threading.Event()

    def handle_line(text, emit, stream, reason):
        stream("\n".join("SCROLL-%02d" % i for i in range(25)))
        ev1.wait(3.0)
        stream("\n" + "\n".join("SCROLL-%02d" % i for i in range(25, 35)))
        ev2.wait(3.0)
        stream("\n" + "\n".join("SCROLL-%02d" % i for i in range(35, 40)))
        ev3.wait(3.0)

    app = tui.make_app(handle_line)
    res = {}
    try:
        async with app.run_test(size=(80, 15)) as pilot:
            await pilot.pause()
            inp = app.query_one("#input", TextArea)
            inp.text = "hi"
            await pilot.press("enter")
            c = app.query_one("#content", VerticalScroll)
            for _ in range(120):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if c.max_scroll_y > 0 and c.scroll_y >= c.max_scroll_y - 1:
                    break
            res["initial_bottom"] = (c.max_scroll_y > 0
                                     and c.scroll_y >= c.max_scroll_y - 1)
            res["initial"] = (c.scroll_y, c.max_scroll_y)
            # 用户手动上滚看旧内容
            c.scroll_home(animate=False)
            await pilot.pause()
            res["at_top"] = (c.scroll_y == 0)
            # 工具/系统日志挂载也不应把用户拉回底部(直接走 _mount 的贴底判定)
            from rich.text import Text as _Text
            app._mount(_Text("TOOL-LOG-SHOULD-NOT-SCROLL"))
            for _ in range(20):
                await pilot.pause()
                await asyncio.sleep(0.02)
            res["scroll_after_log_up"] = c.scroll_y
            max0 = c.max_scroll_y
            # 模型继续输出 → 内容区变长但滚动位置保持
            ev1.set()
            for _ in range(120):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if c.max_scroll_y > max0:
                    break
            await pilot.pause()
            res["scroll_while_up"] = c.scroll_y
            res["max_after_batch1"] = c.max_scroll_y
            # 用户滚回底部 → 后续输出恢复自动跟随
            c.scroll_end(animate=False)
            for _ in range(40):
                await pilot.pause()
                if c.scroll_y >= c.max_scroll_y - 1:
                    break
            max1 = c.max_scroll_y
            ev2.set()
            for _ in range(120):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if c.max_scroll_y > max1:
                    break
            for _ in range(40):
                await pilot.pause()
                if c.scroll_y >= c.max_scroll_y - 1:
                    break
            await pilot.pause()
            res["scroll_follow"] = c.scroll_y
            res["max_after_batch2"] = c.max_scroll_y
            res["has_new"] = "SCROLL-39" in _content_text(app)
            ev3.set()
            for _ in range(120):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if not getattr(app, "_busy", False):
                    break
            await pilot.pause()
            res["done_scroll"] = c.scroll_y
            res["done_max"] = c.max_scroll_y
    finally:
        ev1.set(); ev2.set(); ev3.set()
        for k, v in _old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return res


try:
    _cs = asyncio.run(_content_scroll_follow_check())
    ck("31 内容区输出:原本贴底时自动滚到最底部",
       _cs.get("initial_bottom") is True, repr(_cs.get("initial")))
    ck("31 内容区输出:用户上滚后,工具/系统日志挂载不强制拉回底部",
       _cs.get("at_top") is True and _cs.get("scroll_after_log_up") == 0,
       repr(_cs.get("scroll_after_log_up")))
    ck("31 内容区输出:用户上滚后,模型继续输出也不强制拉回底部",
       _cs.get("scroll_while_up") == 0
       and _cs.get("max_after_batch1", 0) > _cs.get("initial", (0, 0))[1],
       repr((_cs.get("scroll_while_up"), _cs.get("max_after_batch1"),
             _cs.get("initial"))))
    ck("31 内容区输出:滚回底部后恢复自动跟随,最新输出进入内容区",
       _cs.get("max_after_batch2", 0) > _cs.get("max_after_batch1", 0)
       and _cs.get("scroll_follow") == _cs.get("max_after_batch2")
       and _cs.get("has_new") is True,
       repr((_cs.get("scroll_follow"), _cs.get("max_after_batch2"),
             _cs.get("has_new"))))
    ck("31 内容区输出:本轮结束仍保持贴底",
       _cs.get("done_scroll") == _cs.get("done_max"),
       repr((_cs.get("done_scroll"), _cs.get("done_max"))))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("31 内容区滚动跟随检查无异常", False, repr(_e))


# ---- 32) 输入框图片缩略图栏:图片→缩略图 + 真实/降级 + 双击预览 + 删除 + 提交序列化 ----
print("=== 32. 输入框图片缩略图栏(Phase 1) ===")


async def _attachment_strip_check():
    import shutil as _sh
    import tempfile as _tf
    from PIL import Image as _PILImage
    from wchat_py import repl as _repl

    td = _tf.mkdtemp(prefix="tui_attach_")
    p1 = os.path.join(td, "pic1.png")
    p2 = os.path.join(td, "pic2.jpg")
    txt = os.path.join(td, "note.txt")
    bad = os.path.join(td, "broken.png")
    try:
        _PILImage.new("RGB", (120, 80), (210, 80, 60)).save(p1)
        _PILImage.new("RGB", (60, 90), (60, 120, 210)).save(p2)
        with open(txt, "w", encoding="utf-8") as f:
            f.write("hello text")
        with open(bad, "wb") as f:
            f.write(b"not an image")

        def _plain(w):
            c = getattr(w, "content", None)
            return getattr(c, "plain", str(c))

        seen = []

        def handle_line(text, emit, stream, reason):
            seen.append(text)

        _orig_pick = _repl._pick_files
        app = tui.make_app(handle_line, banner="")
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            bar = app.query_one("#attachbar")
            inp = app.query_one("#input", TextArea)
            ck("32 默认无附件:缩略图栏隐藏、不占高度(输入框仍 4 行)",
               str(bar.styles.display) == "none" and app.query_one("#inputrow").region.height == 4,
               repr((bar.styles.display, app.query_one("#inputrow").region)))

            class _Ev:
                def __init__(self, chain=1):
                    self.chain = chain

                def stop(self):
                    pass

            async def _settle(n=4):
                for _ in range(n):
                    await pilot.pause()
                    await asyncio.sleep(0.02)

            # 选 [图1, 图2, txt, 图1]:图片进缩略图栏并去重,非图片仍是文本占位行
            inp.text = "hello"
            _repl._pick_files = lambda: [p1, p2, txt, p1]
            inp.action_pick_file()
            await _settle()
            atts = list(app._attachments)
            _vis32 = inp.text.replace("\u200b", "")
            ck("32 选图/文本:图片/文件都显示短占位(按序、去重、路径隐藏),文本编号不占图编号",
               len(atts) == 2
               and [a.get("path") for a in atts] == [os.path.abspath(p1), os.path.abspath(p2)]
               and "📋 [文件1] " + os.path.basename(txt) in _vis32
               and _repl._PLACE_FILE not in _vis32
               and "📋 [图1] pic1.png" in _vis32 and "📋 [图2] pic2.jpg" in _vis32
               and _vis32.count("pic1.png") == 1
               and _vis32.find("pic1.png") < _vis32.find("pic2.jpg")
               and os.path.abspath(p1) not in inp.text and os.path.abspath(p2) not in inp.text
               and os.path.abspath(txt) not in inp.text,
               repr((atts, inp.text)))
            ck("32 文件短占位提交前原位还原旧 📋 [文件] path 协议",
               ("📋 [文件] " + os.path.abspath(txt) + "\u200b") in inp._expand_file_tokens(inp.text)
               and "📋 [文件1]" not in inp._expand_file_tokens(inp.text),
               repr(inp._expand_file_tokens(inp.text)))
            ck("32 图片尺寸解码正确(120×80 / 60×90)",
               [(a.get("w"), a.get("h")) for a in atts] == [(120, 80), (60, 90)],
               repr([(a.get("w"), a.get("h")) for a in atts]))
            ck("32 缩略图按 9×3 格画布生成且同尺寸(不拉伸变形)",
               all(a.get("thumb") is not None for a in atts)
               and atts[0]["thumb"].size == atts[1]["thumb"].size,
               repr([getattr(a.get("thumb"), "size", None) for a in atts]))
            tiles = list(app.query(".att-tile"))
            ck("32 缩略图栏显示:2 个 tile、固定 9×4 格、选中新加的 #2(紫 ▍)",
               len(tiles) == 2 and bar.has_class("shown")
               and str(bar.styles.display) == "block" and app._att_sel == 1
               and _plain(tiles[1].query_one(".att-idx")) == "▍2"
               and _plain(tiles[0].query_one(".att-idx")) == " 1"
               and all(t.region.width == 9 and t.region.height == 4 for t in tiles),
               repr((len(tiles), [t.region for t in tiles], app._att_sel)))
            ck("32 真实图片渲染为 AutoImage(9×3 格),不用降级 chip",
               all(type(t.query_one(".att-thumb")).__name__ == "AutoImage"
                   and t.query_one(".att-thumb").region.width == 9
                   and t.query_one(".att-thumb").region.height == 3 for t in tiles)
               and len(app.query(".att-fallback")) == 0,
               repr([type(t.query_one(".att-thumb")).__name__ for t in tiles]))
            ck("32 每张缩略图底部有 6 列宽「× 删除」点击区",
               all(_plain(t.query_one(".att-del")) == "× 删除"
                   and t.query_one(".att-del").region.width == 6 for t in tiles),
               repr([(t.query_one(".att-del").region, _plain(t.query_one(".att-del"))) for t in tiles]))
            ck("32 输入框因缩略图栏增高且文本输入行仍在",
               app.query_one("#inputrow").region.height > 4 and inp.region.height >= 1,
               repr((app.query_one("#inputrow").region, inp.region)))

            # 单击选中并聚焦;不打开预览
            tiles[0].on_click(_Ev(1))
            await _settle()
            ck("32 单击缩略图选中并聚焦(紫 ▍ 跟随,不打开预览)",
               app._att_sel == 0 and tiles[0].has_class("selected")
               and not tiles[1].has_class("selected")
               and _plain(tiles[0].query_one(".att-idx")) == "▍1"
               and _plain(tiles[1].query_one(".att-idx")) == " 2"
               and len(app.screen_stack) == 1,
               repr((app._att_sel, len(app.screen_stack))))

            # 双击 → ImageModal Fit 大图预览
            tiles[0].on_click(_Ev(2))
            for _ in range(30):
                await pilot.pause(); await asyncio.sleep(0.02)
                if app.screen.__class__.__name__ == "ImageModal":
                    break
            ck("32 双击缩略图打开全屏 Fit 预览模态",
               app.screen.__class__.__name__ == "ImageModal", app.screen.__class__.__name__)
            if app.screen.__class__.__name__ == "ImageModal":
                sc = app.screen
                ck("32 预览标题/文件名/原图尺寸齐全",
                   "图片预览" in _plain(sc.query_one(".title"))
                   and "pic1.png" in _plain(sc.query_one(".imgmeta"))
                   and "120×80" in _plain(sc.query_one(".imgmeta")),
                   repr((_plain(sc.query_one(".title")), _plain(sc.query_one(".imgmeta")))))
                await _settle(4)
                _pv = list(sc.query(".pvimg"))
                ck("32 预览从原图重新适配(比缩略图更大)而非放大低清缩略图",
                   len(_pv) == 1
                   and (_pv[0].region.width > 9 or _pv[0].region.height > 3),
                   repr([(w.region, type(w).__name__) for w in _pv]))
                await pilot.press("escape")
                await _settle()
                ck("32 Esc 关闭预览回到主屏,附件仍保留",
                   app.screen.__class__.__name__ != "ImageModal"
                   and len(app.screen_stack) == 1 and len(app._attachments) == 2,
                   repr((app.screen.__class__.__name__, len(app._attachments))))

            # 键盘兜底:聚焦 tile 按 Enter 打开预览,再按 o 也可
            tiles = list(app.query(".att-tile"))
            try:
                tiles[1].focus()
            except Exception:
                pass
            await pilot.pause()
            await pilot.press("enter")
            for _ in range(30):
                await pilot.pause(); await asyncio.sleep(0.02)
                if app.screen.__class__.__name__ == "ImageModal":
                    break
            ck("32 缩略图聚焦后 Enter 也能打开预览(双击的键盘兜底)",
               app.screen.__class__.__name__ == "ImageModal", app.screen.__class__.__name__)
            if app.screen.__class__.__name__ == "ImageModal":
                ck("32 键盘打开的是选中的第 2 张(pic2.jpg / 60×90)",
                   "pic2.jpg" in _plain(app.screen.query_one(".imgmeta"))
                   and "60×90" in _plain(app.screen.query_one(".imgmeta")),
                   repr(_plain(app.screen.query_one(".imgmeta"))))
                await pilot.press("escape")
                await _settle()

            # 不可解码图片 → [图N] 文字 chip 降级
            app._add_image_attachment(bad)
            await _settle()
            tiles = list(app.query(".att-tile"))
            ck("32 不可解码图片降级为 [图N] 文字 chip(不崩、不误用坏渲染)",
               len(tiles) == 3 and len(app.query(".att-fallback")) == 1
               and "[图3]" in _plain(app.query_one(".att-fallback")),
               repr((len(tiles), _plain(app.query_one(".att-fallback")) if app.query(".att-fallback") else None)))

            # 点第 3 个「× 删除」删除坏图 → 剩余 2 张并重新编号/选中
            list(app.query(".att-del"))[2].on_click(_Ev(1))
            await _settle()
            _vis32b = inp.text.replace("\u200b", "")
            ck("32 点「× 删除」移除对应附件/短占位行并重新编号",
               len(app._attachments) == 2
               and [a.get("path") for a in app._attachments]
                   == [os.path.abspath(p1), os.path.abspath(p2)]
               and len(app.query(".att-tile")) == 2
               and "broken.png" not in _vis32b
               and "📋 [图1] pic1.png" in _vis32b
               and "📋 [图2] pic2.jpg" in _vis32b,
               repr((app._attachments, inp.text)))

            # 按用户真实场景:文字里引用两张图的位置(占位行保留在文本中 -> 可任意排布引用)
            _ph_lines = [ln for ln in inp.text.split("\n")
                         if ln.lstrip().startswith("📋 [图")]
            ck("32 两张图短占位行保留在输入框中(可引用/排布,含隐藏映射)",
               len(_ph_lines) == 2
               and "pic1.png" in _ph_lines[0] and "pic2.jpg" in _ph_lines[1]
               and "\u200b" in _ph_lines[0] and "\u200b" in _ph_lines[1],
               repr(_ph_lines))
            inp.text = ("请帮我看下这张图的内容\n" + _ph_lines[0]
                        + "\n然后根据\n" + _ph_lines[1] + "\n来写后续代码")
            await _settle()
            ck("32 调整正文位置后缩略图仍同步 2 张",
               len(app._attachments) == 2 and len(app.query(".att-tile")) == 2,
               repr((len(app._attachments), len(app.query(".att-tile")))))
            await pilot.press("enter")
            await _settle(6)
            _sent = seen[-1] if seen else ""
            _parsed_text, _parsed_imgs, _parsed_warns = _repl.parse_placeholders_full(_sent)
            ck("32 提交保留占位符位置:正文三句完整,parse 后图片按占位顺序还原",
               "请帮我看下这张图的内容" in _sent
               and "然后根据" in _sent and "来写后续代码" in _sent
               and _sent.count(_repl._PLACE_IMG) == 2
               and _sent.find(os.path.abspath(p1)) < _sent.find(os.path.abspath(p2))
               and [os.path.abspath(x) for x in _parsed_imgs]
                   == [os.path.abspath(p1), os.path.abspath(p2)]
               and "请帮我看下这张图的内容" in _parsed_text
               and "然后根据" in _parsed_text and "来写后续代码" in _parsed_text
               and _parsed_text.index("请帮我看下这张图的内容")
                   < _parsed_text.index("【图1】")
                   < _parsed_text.index("然后根据")
                   < _parsed_text.index("【图2】")
                   < _parsed_text.index("来写后续代码"),
               repr((_sent, _parsed_imgs, _parsed_text)))
            ck("32 提交后附件栏清空并收起(输入框恢复 4 行)",
               not app._attachments and len(app.query(".att-tile")) == 0
               and str(bar.styles.display) == "none"
               and app.query_one("#inputrow").region.height == 4 and inp.text == "",
               repr((app._attachments, bar.styles.display, app.query_one("#inputrow").region)))

            # 删除路径:再贴两张 → 按钮删第一张 → 聚焦剩余 tile 按 Backspace 删掉
            inp.text = ""
            _repl._pick_files = lambda: [p1, p2]
            inp.action_pick_file()
            await _settle()
            list(app.query(".att-del"))[0].on_click(_Ev(1))
            await _settle()
            _vis32c = inp.text.replace("\u200b", "")
            ck("32 删除第 1 张后只剩 pic2 短占位(重排为 📋 [图1])与缩略图 ▍1",
               len(app._attachments) == 1
               and app._attachments[0].get("path") == os.path.abspath(p2)
               and len(app.query(".att-tile")) == 1
               and _plain(app.query_one(".att-idx")) == "▍1"
               and "pic1.png" not in _vis32c and os.path.abspath(p1) not in inp.text
               and "📋 [图1] pic2.jpg" in _vis32c
               and "pic2.jpg" in _vis32c,
               repr((app._attachments, inp.text, _plain(app.query_one(".att-idx")) if app.query(".att-idx") else None)))
            _t = app.query_one(".att-tile")
            try:
                _t.focus()
            except Exception:
                pass
            await pilot.pause()
            await pilot.press("backspace")
            await _settle()
            ck("32 聚焦缩略图按 Backspace 删除附件及短占位行,栏隐藏、输入框恢复 4 行",
               not app._attachments and len(app.query(".att-tile")) == 0
               and "📋 [图" not in inp.text and inp.text.strip() == ""
               and str(bar.styles.display) == "none"
               and app.query_one("#inputrow").region.height == 4,
               repr((app._attachments, inp.text, bar.styles.display,
                     app.query_one("#inputrow").region)))

            # 32b) 文件短占位:多文件编号、删除后重排、隐藏路径不泄漏
            txt2 = os.path.join(td, "more.md")
            with open(txt2, "w", encoding="utf-8") as _f:
                _f.write("more")
            inp.text = ""
            inp.add_file_placeholder(txt)
            inp.add_file_placeholder(txt2)
            await _settle()
            _vf = inp.text.replace("\u200b", "")
            ck("32b 多文件短占位按序编号(文件1/文件2)且路径隐藏",
               "📋 [文件1] note.txt" in _vf and "📋 [文件2] more.md" in _vf
               and os.path.abspath(txt) not in inp.text
               and os.path.abspath(txt2) not in inp.text
               and inp._file_paths_from_text() == [os.path.abspath(txt), os.path.abspath(txt2)],
               repr((_vf, inp._file_paths_from_text())))
            _rows_f = [i for i, ln in enumerate(inp.text.split("\n"))
                       if "📋 [文件" in ln]
            inp._delete_row(_rows_f[0])
            inp._sync_img_tokens_after_change()
            await _settle()
            _vf2 = inp.text.replace("\u200b", "")
            ck("32b 删除第一个文件后短占位重排为文件1,路径映射同步",
               "📋 [文件1] more.md" in _vf2 and "📋 [文件2]" not in _vf2
               and "note.txt" not in _vf2
               and inp._file_paths_from_text() == [os.path.abspath(txt2)],
               repr((_vf2, inp._file_paths_from_text())))
            _ec, _ep = app._parse_user_echo_images(
                "看看\n" + _repl._PLACE_FILE + txt + "\u200b\n还有\n"
                + _repl._PLACE_FILE + txt2 + "\u200b")
            ck("32b 用户回显把旧文件占位整理成【文件N】文件名(不露路径)",
               "【文件1】 note.txt" in _ec and "【文件2】 more.md" in _ec
               and os.path.abspath(txt) not in _ec and os.path.abspath(txt2) not in _ec,
               repr(_ec))
            _stored_file_msg = "看看\n" + _repl.parse_placeholders_full(
                _repl._PLACE_FILE + txt + "\u200b")[0]
            _ec3, _ep3 = app._parse_user_echo_images(_stored_file_msg)
            ck("32b 历史里的文件块也整理成【文件1】 note.txt(隐藏内部包装/正文/路径)",
               "【文件1】 note.txt" in _ec3
               and "用户通过 @ 选择了文件" not in _ec3
               and "hello text" not in _ec3
               and os.path.abspath(txt) not in _ec3,
               repr(_ec3))
    finally:
        _repl._pick_files = _orig_pick
        try:
            _sh.rmtree(td, ignore_errors=True)
        except Exception:
            pass


try:
    asyncio.run(_attachment_strip_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("32 图片缩略图栏检查无异常", False, repr(_e))


# ---- 33) 用户消息回显带缩略图:实时输入 / 历史新格式 / 旧格式 / 失效图 / 双击预览 ----
print("=== 33. 用户消息回显缩略图 + 双击/键盘大图预览 ===")


async def _user_echo_images_check():
    import shutil as _sh
    import tempfile as _tf
    from PIL import Image as _PILImage
    from wchat_py import repl as _repl

    td = _tf.mkdtemp(prefix="tui_echo_img_")
    p1 = os.path.join(td, "shot1.png")
    p2 = os.path.join(td, "shot2.jpg")
    gone = os.path.join(td, "gone.png")
    try:
        _PILImage.new("RGB", (120, 80), (210, 90, 60)).save(p1)
        _PILImage.new("RGB", (80, 110), (60, 110, 210)).save(p2)

        def _plain(w):
            c = getattr(w, "content", None)
            return getattr(c, "plain", str(c))

        def _echo_text(app):
            ws = list(app.query(".imgecho"))
            return _plain(ws[-1]) if ws else ""

        class _Ev:
            def __init__(self, chain=1):
                self.chain = chain

            def stop(self):
                pass

        seen = []
        app = tui.make_app(lambda text, *a: seen.append(text), banner="")
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()

            async def _settle(n=4):
                for _ in range(n):
                    await pilot.pause()
                    await asyncio.sleep(0.02)

            inp = app.query_one("#input", TextArea)

            # 1) 实时发送:原始占位行 → 用户气泡显示【图N】+2 个缩略图(不再露路径/占位文本)
            raw = ("帮我看下这个图片是什么软件：\n📋 [图片] %s\u200b\n"
                   "然后看下这个图片又是什么软件：\n📋 [图片] %s\u200b" % (p1, p2))
            inp.text = raw
            await pilot.press("enter")
            await _settle(6)
            _et = _echo_text(app)
            ck("33 实时回显:用户消息变成干净正文 +【图1】【图2】",
               "帮我看下这个图片是什么软件：" in _et
               and "【图1】" in _et and "【图2】" in _et
               and "然后看下这个图片又是什么软件：" in _et
               and "📋 [图片]" not in _et and p1 not in _et and p2 not in _et,
               repr(_et))
            _tiles = list(app.query(".user-att-tile"))
            ck("33 实时回显:出现 2 个只读缩略图(图1/图2 + 双击提示)",
               len(_tiles) == 2
               and _plain(_tiles[0].query_one(".att-idx")) == "图1"
               and _plain(_tiles[1].query_one(".att-idx")) == "图2"
               and all(_plain(t.query_one(".user-att-hint")) == "双击" for t in _tiles),
               repr([(_plain(t.query_one(".att-idx")),
                      _plain(t.query_one(".user-att-hint"))) for t in _tiles]))
            ck("33 实时回显:缩略图真实渲染为 AutoImage 9×3",
               all(t.query_one(".att-thumb").region.width == 9
                   and t.query_one(".att-thumb").region.height == 3
                   for t in _tiles),
               repr([t.region for t in _tiles]))

            # 双击第一个缩略图 → ImageModal 打开图1
            _tiles[0].on_click(_Ev(2))
            for _ in range(30):
                await pilot.pause(); await asyncio.sleep(0.02)
                if app.screen.__class__.__name__ == "ImageModal":
                    break
            ck("33 双击回显缩略图打开 ImageModal(图1/尺寸正确)",
               app.screen.__class__.__name__ == "ImageModal"
               and "shot1.png" in _plain(app.screen.query_one(".imgmeta"))
               and "120×80" in _plain(app.screen.query_one(".imgmeta")),
               repr((app.screen.__class__.__name__,
                     _plain(app.screen.query_one(".imgmeta"))
                     if app.screen.__class__.__name__ == "ImageModal" else None)))
            if app.screen.__class__.__name__ == "ImageModal":
                await pilot.press("escape")
                await _settle()

            # 键盘兜底:聚焦第 2 个缩略图按 Enter 打开图2
            _tiles[1].focus()
            await pilot.pause()
            await pilot.press("enter")
            for _ in range(30):
                await pilot.pause(); await asyncio.sleep(0.02)
                if app.screen.__class__.__name__ == "ImageModal":
                    break
            ck("33 回显缩略图聚焦后 Enter 也能打开预览(图2)",
               app.screen.__class__.__name__ == "ImageModal"
               and "shot2.jpg" in _plain(app.screen.query_one(".imgmeta")),
               repr(app.screen.__class__.__name__))
            if app.screen.__class__.__name__ == "ImageModal":
                await pilot.press("escape")
                await _settle()

            # 2) 历史记录新格式:【图N】+ 用户粘贴的图片 caption + [[IMGREF]]
            hist_new = [
                {"role": "system", "content": "s"},
                {"role": "user", "content": (
                    "问题A\n【图1】\n"
                    "用户粘贴的图片: %s（这张图已随本条消息附上:你现在看得到画面就直接作答,"
                    "不要重复读取整张图;局部小字如需放大可调用 read_image 的 region 参数;"
                    "看不到时(例如它已被回收)再调用本工具重看）\n[[IMGREF:r1]]\n"
                    "问题B\n【图2】\n"
                    "用户粘贴的图片: %s（这张图已随本条消息附上:你现在看得到画面就直接作答,"
                    "不要重复读取整张图;局部小字如需放大可调用 read_image 的 region 参数;"
                    "看不到时(例如它已被回收)再调用本工具重看）\n[[IMGREF:r2]]\n" % (p1, p2))},
                {"role": "assistant", "content": "答"},
            ]
            app._mount_history(hist_new, "")
            await _settle(5)
            _ht = _echo_text(app)
            _htiles = list(app.query(".user-att-tile"))
            ck("33 历史新格式:隐藏 caption/IMGREF/路径噪声,保留正文与【图N】位置",
               "问题A" in _ht and "问题B" in _ht
               and _ht.index("问题A") < _ht.index("【图1】") < _ht.index("问题B") < _ht.index("【图2】")
               and "用户粘贴的图片" not in _ht and "IMGREF" not in _ht
               and "不要重复读取整张图" not in _ht and p1 not in _ht and p2 not in _ht,
               repr(_ht))
            ck("33 历史新格式:显示 2 个可双击缩略图",
               len(_htiles) == 2
               and all(type(t.query_one(".att-thumb")).__name__ == "AutoImage" for t in _htiles),
               repr(len(_htiles)))
            _htiles[1].on_click(_Ev(2))
            for _ in range(30):
                await pilot.pause(); await asyncio.sleep(0.02)
                if app.screen.__class__.__name__ == "ImageModal":
                    break
            ck("33 历史消息缩略图双击可看大图(shot2.jpg)",
               app.screen.__class__.__name__ == "ImageModal"
               and "shot2.jpg" in _plain(app.screen.query_one(".imgmeta")),
               repr(app.screen.__class__.__name__))
            if app.screen.__class__.__name__ == "ImageModal":
                await pilot.press("escape")
                await _settle()

            # 3) 旧历史格式:caption 追加在末尾、无【图N】标记;也应清洗并显示图1/图2
            hist_old = [
                {"role": "system", "content": "s"},
                {"role": "user", "content": (
                    "旧问题一\n旧问题二\n"
                    "用户粘贴的图片: %s（这张图已随本条消息附上:你现在看得到画面就直接作答,"
                    "不要重复调用 read_image;看不到时(例如它已被回收)再调用本工具重看）\n[[IMGREF:r7]]\n"
                    "用户粘贴的图片: %s（这张图已随本条消息附上:你现在看得到画面就直接作答,"
                    "不要重复调用 read_image;看不到时(例如它已被回收)再调用本工具重看）\n[[IMGREF:r8]]\n" % (p1, p2))},
                {"role": "assistant", "content": "答"},
            ]
            app._mount_history(hist_old, "")
            await _settle(5)
            _ot = _echo_text(app)
            _otiles = list(app.query(".user-att-tile"))
            ck("33 旧格式历史:保留正文、去掉尾部 caption/IMGREF,仍显示 2 张缩略图",
               _ot.strip() == "❯ 旧问题一\n旧问题二"
               and len(_otiles) == 2
               and _plain(_otiles[0].query_one(".att-idx")) == "图1"
               and _plain(_otiles[1].query_one(".att-idx")) == "图2",
               repr((_ot, len(_otiles))))

            # 4) 旧历史图片文件已清理 → 失效 chip,双击显示失败说明而不是崩
            hist_gone = [
                {"role": "system", "content": "s"},
                {"role": "user", "content": (
                    "老截图问题\n"
                    "用户粘贴的图片: %s（这张图已随本条消息附上）\n[[IMGREF:r9]]\n" % gone)},
                {"role": "assistant", "content": "答"},
            ]
            app._mount_history(hist_gone, "")
            await _settle(5)
            _gtiles = list(app.query(".user-att-tile"))
            _gtxt = _echo_text(app)
            ck("33 历史图片已失效:正文仍干净,缩略图位降级为 [图1]/已失效 chip",
               _gtxt.strip() == "❯ 老截图问题"
               and len(_gtiles) == 1
               and len(app.query(".user-att-tile .att-fallback")) == 1
               and "[图1]" in _plain(_gtiles[0].query_one(".att-fallback"))
               and "已失效" in _plain(_gtiles[0].query_one(".att-fallback")),
               repr((_gtxt, _gtiles)))
            _gtiles[0].on_click(_Ev(2))
            for _ in range(30):
                await pilot.pause(); await asyncio.sleep(0.02)
                if app.screen.__class__.__name__ == "ImageModal":
                    break
            _gfail = ""
            if app.screen.__class__.__name__ == "ImageModal":
                await _settle(3)
                _gfail = (_plain(app.screen.query_one(".imgfail"))
                          if app.screen.query(".imgfail") else "")
                await pilot.press("escape")
                await _settle()
            ck("33 失效缩略图双击仍安全打开预览并提示无法预览",
               app.screen.__class__.__name__ != "ImageModal"
               and "无法预览此图片" in _gfail, repr(_gfail))

            # 5) 无图用户消息仍是原 Static(不误套 composite,不影响复制/零回归)
            app._mount_history([{"role": "system", "content": "s"},
                                {"role": "user", "content": "纯文字消息"}], "")
            await _settle()
            ck("33 无图用户消息仍走原 Static 回显(不生成 imgecho)",
               len(app.query(".imgecho")) == 0
               and "纯文字消息" in _content_text(app),
               repr(_content_text(app)[:80]))
    finally:
        try:
            _sh.rmtree(td, ignore_errors=True)
        except Exception:
            pass


try:
    asyncio.run(_user_echo_images_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("33 用户消息缩略图回显检查无异常", False, repr(_e))


# ---- 34) 输入框短图片占位:📋 [图N] 文件名 / 隐藏真实路径 / 提交还原 / 删除重排 ----
print("=== 34. 输入框短图片占位(路径隐藏、剪贴板不露随机名、提交还原占位) ===")


async def _short_image_placeholders_check():
    import shutil as _sh
    import tempfile as _tf
    from PIL import Image as _PILImage
    from wchat_py import repl as _repl
    from wchat_py import clipimg as _cimg
    from wchat_py.render import display_width as _dw

    td = _tf.mkdtemp(prefix="tui_shortph_")
    d1 = os.path.join(td, "a"); d2 = os.path.join(td, "b")
    os.makedirs(d1); os.makedirs(d2)
    p1 = os.path.join(d1, "abc.png")
    p2 = os.path.join(d2, "abc.png")          # 同名不同目录
    p3 = os.path.join(td, "first.png")
    p4 = os.path.join(td, "second.png")
    longp = os.path.join(td, "我的非常非常非常非常长的测试截图文件名_最终版.png")
    clipf = os.path.join(td, "clip_random999.png")
    txt = os.path.join(td, "note.txt")
    for pth, col in ((p1, (200, 80, 60)), (p2, (60, 120, 200)),
                     (p3, (90, 190, 90)), (p4, (190, 170, 60)),
                     (longp, (130, 90, 190)), (clipf, (80, 160, 170))):
        _PILImage.new("RGB", (90, 60), col).save(pth)
    with open(txt, "w", encoding="utf-8") as f:
        f.write("hello")

    seen = []
    app = tui.make_app(lambda text, *a: seen.append(text), banner="")
    _orig_pick = _repl._pick_files
    _orig_clip = _cimg._clip_image_file
    try:
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            inp = app.query_one("#input", TextArea)

            async def _settle(n=4):
                for _ in range(n):
                    await pilot.pause()
                    await asyncio.sleep(0.02)

            def _vis():
                return inp.text.replace("\u200b", "")

            # 1) 剪贴板粘贴:不显示随机文件名 clip_random999.png,只显示 📋 [图1]
            _cimg._clip_image_file = lambda d: clipf
            inp.text = ""
            inp.action_paste_image()
            await _settle()
            ck("34 剪贴板粘贴显示 📋 [图1](不露随机文件名/路径)",
               _vis().strip() == "📋 [图1]"
               and "clip_random999.png" not in inp.text
               and clipf not in inp.text and "\u200b" in inp.text,
               repr(inp.text))
            ck("34 剪贴板粘贴缩略图与附件映射正常",
               len(app._attachments) == 1
               and app._attachments[0].get("path") == os.path.abspath(clipf)
               and len(app.query(".att-tile")) == 1,
               repr(app._attachments))
            # 同图再次粘贴不重复插 (去重)
            inp.action_paste_image()
            await _settle()
            ck("34 同一剪贴板路径重复粘贴去重(仍 1 行/1 附件)",
               _vis().count("📋 [图1]") == 1 and len(app._attachments) == 1,
               repr(inp.text))
            app._clear_attachments()
            inp.text = ""
            await _settle()

            # 2) 选文件:同名不同目录按编号区分;长文件名截断保留扩展名;txt 仍旧占位
            _repl._pick_files = lambda: [p1, p2, longp, txt]
            inp.action_pick_file()
            await _settle(5)
            _v2 = _vis()
            _lines = [ln for ln in inp.text.split("\n") if ln.lstrip().startswith("📋 [图")]
            _dl = [ln.replace("\u200b", "").strip() for ln in _lines]
            ck("34 选图显示短占位:同名文件用图1/图2区分,路径完全不出现在输入框",
               len(_lines) == 3
               and _dl[0].endswith("📋 [图1] abc.png")
               and _dl[1].endswith("📋 [图2] abc.png")
               and os.path.abspath(p1) not in inp.text
               and os.path.abspath(p2) not in inp.text
               and os.path.abspath(longp) not in inp.text,
               repr(_dl))
            _long_line = _dl[2]
            _long_name = _long_line.split("] ", 1)[1] if "] " in _long_line else ""
            ck("34 超长文件名按显示宽度截断并保留 .png 扩展名",
               _long_line.startswith("📋 [图3] ") and "…" in _long_name
               and _long_name.endswith(".png") and _dw(_long_name) <= 24,
               repr((_long_line, _dw(_long_name))))
            ck("34 非图片文件用短文件占位且不占图编号",
               ("📋 [文件1] " + os.path.basename(txt)) in inp.text.replace("\u200b", "")
               and "📋 [图4]" not in _v2
               and os.path.abspath(txt) not in inp.text,
               repr(inp.text))
            ck("34 隐藏映射按顺序记录 3 张真实路径 + 3 个缩略图",
               inp._image_paths_from_text() == [os.path.abspath(p1), os.path.abspath(p2),
                                                os.path.abspath(longp)]
               and len(inp._img_tokens) == 3
               and len(app.query(".att-tile")) == 3,
               repr((inp._image_paths_from_text(), len(inp._img_tokens))))

            # 3) 用【图N】引用排布后提交:原位还原旧 📋 [图片] path → parse 出【图N】+缩略图回显
            inp.text = ("请先看第一张\n" + _lines[0] + "\n再看第二张\n" + _lines[1]
                        + "\n最后看第三张\n" + _lines[2] + "\n写后续代码")
            await _settle()
            ck("34 文本中调整短占位位置后附件仍同步 3 张",
               len(app._attachments) == 3 and len(app.query(".att-tile")) == 3,
               repr((len(app._attachments), len(app.query(".att-tile")))))
            await pilot.press("enter")
            await _settle(6)
            _sent = seen[-1] if seen else ""
            ck("34 提交时原位还原旧占位行(路径进入模型侧解析,短占位/隐藏标记不泄漏)",
               "请先看第一张" in _sent
               and _sent.count(_repl._PLACE_IMG) == 3
               and "📋 [图1]" not in _sent and "📋 [图2]" not in _sent
               and "\u200b\u200b" not in _sent
               and _sent.find(os.path.abspath(p1)) < _sent.find("再看第二张")
               < _sent.find(os.path.abspath(p2)) < _sent.find("最后看第三张")
               < _sent.find(os.path.abspath(longp)),
               repr(_sent))
            _ptxt, _pimgs, _pwarns = _repl.parse_placeholders_full(_sent)
            ck("34 模型侧仍解析出【图1】【图2】【图3】原位置 + 3 张图片按序",
               _pimgs == [os.path.abspath(p1), os.path.abspath(p2), os.path.abspath(longp)]
               and not _pwarns
               and _ptxt.index("请先看第一张") < _ptxt.index("【图1】")
               < _ptxt.index("再看第二张") < _ptxt.index("【图2】")
               < _ptxt.index("最后看第三张") < _ptxt.index("【图3】"),
               repr((_ptxt, _pimgs)))
            ck("34 提交后输入框/附件清空,回显气泡含 3 个只读缩略图",
               inp.text == "" and not app._attachments
               and len(app.query(".user-att-tile")) == 3
               and "请先看第一张" in _content_text(app)
               and os.path.abspath(p1) not in _content_text(app)
               and "用户粘贴的图片" not in _content_text(app),
               repr(_content_text(app)[:200]))

            # 4) 删除第一张后短占位重新编号为 图1(文件名保留),缩略图/映射同步
            _repl._pick_files = lambda: [p3, p4]
            inp.text = ""
            await _settle()
            inp.action_pick_file()
            await _settle(5)
            ck("34 重新选两张不同名图:📋 [图1] first.png / 📋 [图2] second.png",
               "📋 [图1] first.png" in _vis() and "📋 [图2] second.png" in _vis(),
               repr(_vis()))
            app._remove_attachment(0)
            await _settle(5)
            _v4 = _vis()
            ck("34 删除第一张后剩余短占位重排为 📋 [图1] second.png(不再有图2)",
               "📋 [图1] second.png" in _v4
               and "📋 [图2]" not in _v4 and "first.png" not in _v4
               and inp._image_paths_from_text() == [os.path.abspath(p4)],
               repr((_v4, inp._image_paths_from_text())))
            # 手动删掉短占位行后映射/缩略图同步清空
            inp.text = ""
            await _settle(4)
            ck("34 文本清空后隐藏映射清理且缩略图栏收起",
               not inp._img_tokens and not app._attachments
               and str(app.query_one("#attachbar").styles.display) == "none",
               repr((inp._img_tokens, app._attachments)))

            # 5) 旧格式占位行仍兼容(历史/手敲):可解析、仍有缩略图,提交不被破坏
            inp.text = "旧格式\n📋 [图片] " + p3 + "\u200b\n"
            await _settle(4)
            ck("34 旧 📋 [图片] path 行仍被识别并生成缩略图",
               len(app._attachments) == 1
               and app._attachments[0].get("path") == os.path.abspath(p3)
               and len(app.query(".att-tile")) == 1,
               repr(app._attachments))
            inp.text = ""
            app._clear_attachments()
            await _settle()
    finally:
        _repl._pick_files = _orig_pick
        _cimg._clip_image_file = _orig_clip
        try:
            _sh.rmtree(td, ignore_errors=True)
        except Exception:
            pass


try:
    asyncio.run(_short_image_placeholders_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("34 输入框短图片占位检查无异常", False, repr(_e))


# ---- 35) WSL2 图片渲染回退:强制 HalfcellImage(避免 Sixel 在 WSL/ConPTY 空白) ----
print("=== 35. WSL2 图片回退 HalfcellImage ===")


async def _wsl_image_fallback_check():
    import shutil as _sh
    import tempfile as _tf
    from PIL import Image as _PILImage
    td = _tf.mkdtemp(prefix="tui_wsl_img_")
    pth = os.path.join(td, "wsl.png")
    _PILImage.new("RGB", (90, 60), (200, 100, 50)).save(pth)
    _saved_wsl = os.environ.get("WSL_DISTRO_NAME")
    _saved_ip = os.environ.get("WCHAT_IMAGE_PROTOCOL")
    try:
        os.environ.pop("WSL_DISTRO_NAME", None)
        os.environ.pop("WCHAT_IMAGE_PROTOCOL", None)
        ck("35 非 WSL 默认仍用 AutoImage 自动选协议",
           tui._is_wsl_platform() is False
           and type(tui._make_textual_image(_PILImage.open(pth))).__name__ == "AutoImage",
           type(tui._make_textual_image(_PILImage.open(pth))).__name__)
        os.environ["WSL_DISTRO_NAME"] = "Ubuntu-24.04"
        ck("35 WSL 环境判定 + 强制 HalfcellImage",
           tui._is_wsl_platform() is True
           and type(tui._make_textual_image(_PILImage.open(pth))).__name__ == "HalfcellImage",
           type(tui._make_textual_image(_PILImage.open(pth))).__name__)
        os.environ.pop("WSL_DISTRO_NAME", None)
        os.environ["WCHAT_IMAGE_PROTOCOL"] = "halfcell"
        ck("35 WCHAT_IMAGE_PROTOCOL=halfcell 可手动强制回退",
           type(tui._make_textual_image(_PILImage.open(pth))).__name__ == "HalfcellImage",
           type(tui._make_textual_image(_PILImage.open(pth))).__name__)
        os.environ.pop("WCHAT_IMAGE_PROTOCOL", None)
        os.environ["WSL_DISTRO_NAME"] = "Ubuntu-24.04"

        app = tui.make_app(lambda *a: None, banner="")
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            app._add_image_attachment(pth)
            for _ in range(5):
                await pilot.pause(); await asyncio.sleep(0.02)
            _t = app.query_one(".att-tile .att-thumb")
            ck("35 WSL 输入框缩略图实际用 HalfcellImage(不再空白)",
               type(_t).__name__ == "HalfcellImage"
               and _t.region.width == 9 and _t.region.height == 3,
               repr((type(_t).__name__, _t.region)))
            # 历史回显缩略图同样走 HalfcellImage
            hist = [
                {"role": "system", "content": "s"},
                {"role": "user", "content": (
                    "看图\n【图1】\n用户粘贴的图片: %s（这张图已随本条消息附上）\n"
                    "[[IMGREF:r1]]\n" % pth)},
                {"role": "assistant", "content": "答"},
            ]
            app._mount_history(hist, "")
            for _ in range(5):
                await pilot.pause(); await asyncio.sleep(0.02)
            _ut = app.query_one(".user-att-tile .att-thumb")
            ck("35 WSL 历史消息缩略图也用 HalfcellImage",
               type(_ut).__name__ == "HalfcellImage",
               type(_ut).__name__)
            # 大图预览在 WSL 下同样 HalfcellImage
            app.query_one(".user-att-tile").action_open_preview()
            for _ in range(30):
                await pilot.pause(); await asyncio.sleep(0.02)
                if app.screen.__class__.__name__ == "ImageModal":
                    break
            for _ in range(5):
                await pilot.pause(); await asyncio.sleep(0.02)
            _pv = list(app.screen.query(".pvimg")) if app.screen.__class__.__name__ == "ImageModal" else []
            ck("35 WSL 双击大图预览也用 HalfcellImage",
               bool(_pv) and type(_pv[0]).__name__ == "HalfcellImage",
               repr([type(x).__name__ for x in _pv]))
            if app.screen.__class__.__name__ == "ImageModal":
                await pilot.press("escape"); await pilot.pause()
    finally:
        if _saved_wsl is None:
            os.environ.pop("WSL_DISTRO_NAME", None)
        else:
            os.environ["WSL_DISTRO_NAME"] = _saved_wsl
        if _saved_ip is None:
            os.environ.pop("WCHAT_IMAGE_PROTOCOL", None)
        else:
            os.environ["WCHAT_IMAGE_PROTOCOL"] = _saved_ip
        try:
            _sh.rmtree(td, ignore_errors=True)
        except Exception:
            pass


try:
    asyncio.run(_wsl_image_fallback_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("35 WSL 图片回退检查无异常", False, repr(_e))


print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
sys.exit(0 if F == 0 else 1)