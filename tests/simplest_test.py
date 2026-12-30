#!/usr/bin/env python3
"""-simplest 极简模式闸门。

覆盖面:
  A. 单元:simplest.enabled() 受 WCHAT_SIMPLEST 控制;quiet_stdout 开时吞 stdout、关时透传;
     run_tool 开时吞工具 stdout 且**返回值不变**、关时原样。
  B. TUI headless(Textual run_test):
     · 开:正文照常流式上屏;思考、工具横幅(经 stdout)全隐藏;有一条状态行且结束由
       「正在处理中,请稍后...」改成「处理完成」。
     · 关(不加 -simplest):思考/工具/正文都照旧显示,且**没有**状态行 —— 证明默认档不受影响。
  C. 一回合内正文↔工具逐段循环;D. 前台耗时 shell 倒计时。
  E. 可点击活动折叠块:折叠隐藏/点击展开思考+工具摘要/再点收起/运行中展开/历史加载不变。

textual 未安装 → SKIP(rc=77,不计红)。用法:python3 tests/simplest_test.py
"""
import asyncio
import io
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.environ["WCHAT_NO_SETUP"] = "1"

P = F = 0


def ck(name, ok, detail=""):
    global P, F
    if ok:
        P += 1
        print("  ok   %s" % name)
    else:
        F += 1
        print("  FAIL %s%s" % (name, (": " + detail) if detail else ""))


# ---------- A. 单元(与 textual 无关,先跑)----------
from wchat_py import simplest  # noqa: E402


_TFKEYS = ("WCHAT_TF", "WCHAT_SIMPLEST", "WCHAT_THINK_FULL")


def _tfw(mode, fn):
    """临时设 WCHAT_TF=mode(None=清空→默认 0/极简);同时清 WCHAT_SIMPLEST/THINK_FULL,结束后还原。"""
    old = {k: os.environ.get(k) for k in _TFKEYS}
    for k in _TFKEYS:
        os.environ.pop(k, None)
    if mode is not None:
        os.environ["WCHAT_TF"] = mode
    try:
        return fn()
    finally:
        for k in _TFKEYS:
            if old[k] is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = old[k]


# 三档派生态:0/默认=极简,1=off,2=on;旧 WCHAT_SIMPLEST=1 仍兼容
ck("默认(无 env)= 极简 enabled=True", _tfw(None, simplest.enabled) is True)
ck("WCHAT_TF=0(极简)→ enabled=True", _tfw("0", simplest.enabled) is True)
ck("WCHAT_TF=1(off)→ enabled=False", _tfw("1", simplest.enabled) is False)
ck("WCHAT_TF=2(on)→ enabled=False", _tfw("2", simplest.enabled) is False)
ck("旧 WCHAT_SIMPLEST=1 → enabled=True(兼容)",
   _tfw(None, lambda: (os.environ.__setitem__("WCHAT_SIMPLEST", "1"), simplest.enabled())[1]) is True)

# 状态行"跑马灯"帧:结尾点数 1→2→3→1 循环
_wt = [simplest.working_text(i) for i in range(4)]
ck("working_text 帧循环 . → .. → ... → .(回到 1 点)",
   _wt == ["正在处理中,请稍后.", "正在处理中,请稍后..",
           "正在处理中,请稍后...", "正在处理中,请稍后."], repr(_wt))
ck("working_text frame=4 继续循环(回到两点)", simplest.working_text(4) == "正在处理中,请稍后..",
   repr(simplest.working_text(4)))


def _quiet_writes():
    """开 simplest:quiet_stdout 期间写 stdout 被吞,出来后恢复。返回 (期间的次数, 是否恢复)。"""
    buf = io.StringIO()
    old = sys.stdout
    sys.stdout = buf
    try:
        with simplest.quiet_stdout() as q:
            sys.stdout.write("SHOULD-BE-SWALLOWED")
        # 退出上下文后 sys.stdout 应恢复成 buf(我们临时设的那个)
        restored = (sys.stdout is buf)
    finally:
        sys.stdout = old
    return buf.getvalue(), restored


_got, _restored = _tfw("0", _quiet_writes)
ck("简化档:quiet_stdout 吞掉 stdout 写", _got == "", repr(_got))
ck("simplest 开:quiet_stdout 退出后恢复 sys.stdout", _restored is True)


def _quiet_passthru():
    buf = io.StringIO()
    old = sys.stdout
    sys.stdout = buf
    try:
        with simplest.quiet_stdout():
            sys.stdout.write("VISIBLE")
    finally:
        sys.stdout = old
    return buf.getvalue()


ck("非极简(-tf=1):quiet_stdout 是 no-op(写透传)", _tfw("1", _quiet_passthru) == "VISIBLE")


def _run_tool_quiet():
    out = io.StringIO()
    old = sys.stdout
    sys.stdout = out
    try:
        r = simplest.run_tool(lambda n, a: (sys.stdout.write("TOOL-OUT"), "RET")[1], "x", "{}")
    finally:
        sys.stdout = old
    return r, out.getvalue()


_r_ret, _r_out = _tfw("0", _run_tool_quiet)
ck("简化档:run_tool 吞工具 stdout", _r_out == "", repr(_r_out))
ck("简化档:run_tool 仍返回工具结果", _r_ret == "RET", repr(_r_ret))

_r_ret2, _r_out2 = _tfw("1", _run_tool_quiet)
ck("非极简(-tf=1):run_tool 原样(输出透传+结果不变)", _r_out2 == "TOOL-OUT" and _r_ret2 == "RET",
   repr((_r_out2, _r_ret2)))


# ---------- B. TUI headless(需 textual)----------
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
    if not os.environ.get("WCHAT_TUI_REEXEC"):
        for _exe in (os.environ.get("WCHAT_TUI_PY"),
                     os.path.expanduser("~/.ct/venv/bin/python"),
                     os.path.join(REPO, ".scratch", "tui_venv", "bin", "python")):
            if _exe and os.path.exists(_exe) and _import_textual_ok(_exe):
                os.environ["WCHAT_TUI_REEXEC"] = "1"
                os.execv(_exe, [_exe, os.path.abspath(__file__)] + sys.argv[1:])
    print("SKIP: textual 未安装且找不到带 textual 的解释器(TUI 为可选功能;可设 WCHAT_TUI_PY)")
    print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
    sys.exit(77 if F == 0 else 1)

from wchat_py import tui  # noqa: E402
from textual.widgets import TextArea  # noqa: E402
from textual.containers import VerticalScroll  # noqa: E402


def _content_text(app):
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


async def _run_once(simplest_on):
    os.environ.pop("WCHAT_SIMPLEST", None)
    os.environ.pop("WCHAT_THINK_FULL", None)
    os.environ["WCHAT_TF"] = "0" if simplest_on else "1"   # 0=极简 1=off

    def handle_line(text, emit, stream, reason):
        reason("(思考中…)")                       # 思考:simplest 下应隐藏
        for ch in ("回答:" + text):
            stream(ch)                            # 正文:走 stream(非 stdout),始终应显示
        sys.stdout.write("[工具] 已完成\n")         # 工具横幅:走 stdout(同真实 _run_tool_tui),simplest 下应隐藏

    app = tui.make_app(handle_line)
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea)
        inp.text = "hello"
        await pilot.press("enter")
        await pilot.pause()
        await asyncio.sleep(0.5)
        await pilot.pause()
        return _content_text(app)


# 状态行颜色渐变(需 app 实例构造方法;make_app 不需 run_test 即可调其方法)
try:
    from wchat_py.simplest import working_text as _wt_fn
    _app0 = tui.make_app(lambda *a: None)
    _c0 = [sp.style for sp in _app0._simplest_status_text(0).spans]
    _c1 = [sp.style for sp in _app0._simplest_status_text(1).spans]
    _base_len = len(_wt_fn(0).rstrip("."))          # 去掉结尾点后的"正文"长度,做等长对比
    ck("状态行是渐变(单帧 ≥3 种颜色,不是纯色)", len(set(_c0)) >= 3, repr(len(set(_c0))))
    ck("状态行颜色随相位流动(正文每字颜色序列 phase0≠phase1)",
       _c0[:_base_len] != _c1[:_base_len], repr((_c0[:3], _c1[:3])))
    ck("渐变不改 plain 文本(仍以 请稍后+点 结尾)",
       _app0._simplest_status_text(2).plain == "正在处理中,请稍后...",
       repr(_app0._simplest_status_text(2).plain))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("状态行渐变检查无异常", False, repr(_e))


async def _anim_check():
    """确定性验证状态行"跑马灯":直接驱动 begin→tick×3→done,读 widget 文本。

    不依赖真实定时器/墙钟(handle_line 瞬回,定时器来不及跑),直接调 _simplest_tick(),
    证明"每帧把结尾点推进一位并循环"这条逻辑 + widget 更新是通的。
    """
    os.environ["WCHAT_TF"] = "0"
    app = tui.make_app(lambda *a: None)
    seq = []
    async with app.run_test() as pilot:
        await pilot.pause()
        app._simplest_begin()
        await pilot.pause()
        seq.append(_content_text(app))
        for _ in range(3):
            app._simplest_tick()
            await pilot.pause()
            seq.append(_content_text(app))
        app._simplest_done()
        await pilot.pause()
        seq.append(_content_text(app))
    os.environ.pop("WCHAT_TF", None)
    return seq


try:
    _seq = asyncio.run(_anim_check())
    _dots = []
    for _s in _seq[:-1]:
        _line = [ln for ln in _s.split("\n") if "正在处理中" in ln]
        _tail = _line[-1].split("请稍后", 1)[-1] if _line else ""
        _dots.append(_tail.count("."))
    ck("跑马灯:起始 1 点", _dots[:1] == [1], repr(_seq[0][-60:]))
    ck("跑马灯:1→2→3→1 循环(直接驱动 tick)", _dots == [1, 2, 3, 1], repr(_dots))
    ck("跑马灯:结束后变「处理完成」(动画停)",
       "处理完成" in _seq[-1] and "正在处理中" not in _seq[-1], repr(_seq[-1][-60:]))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("跑马灯 begin/tick/done 无异常", False, repr(_e))

try:
    _ts = asyncio.run(_run_once(True))
    ck("TUI simplest开:正文流式上屏(回答:hello)", "回答:hello" in _ts, repr(_ts[-160:]))
    ck("TUI simplest开:思考隐藏(无 思考中)", "思考中" not in _ts, repr(_ts[-160:]))
    ck("TUI simplest开:工具横幅隐藏(无 已完成)", "已完成" not in _ts, repr(_ts[-160:]))
    ck("TUI simplest开:状态行结束变成「处理完成」", "处理完成" in _ts, repr(_ts[-160:]))
    ck("TUI simplest开:「正在处理中」已被改写成处理完成(不残留)",
       "正在处理中" not in _ts, repr(_ts[-160:]))

    _tn = asyncio.run(_run_once(False))
    ck("TUI 默认(不加-simplest):正文显示", "回答:hello" in _tn, repr(_tn[-160:]))
    ck("TUI 默认:思考显示(有 思考中)", "思考中" in _tn, repr(_tn[-160:]))
    ck("TUI 默认:工具横幅显示(有 已完成)", "已完成" in _tn, repr(_tn[-160:]))
    ck("TUI 默认:无状态行(无 处理完成)", "处理完成" not in _tn, repr(_tn[-160:]))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("TUI simplest/默认 行为检查无异常", False, repr(_e))


# ---- C. 一回合内"正文↔工具"交替 → 状态行逐段循环(正在处理中 → 处理完成,逐段重来)----
async def _run_segments():
    os.environ["WCHAT_TF"] = "0"

    def handle_line(text, emit, stream, reason):
        reason("(思考中…)")
        stream("PROSE-ONE ")                 # 段1正文
        sys.stdout.write("[工具1] run\n")     # 工具轮边界 1
        stream("PROSE-TWO ")                 # 段2正文
        sys.stdout.write("[工具2] run\n")     # 工具轮边界 2
        stream("PROSE-THREE")                # 段3正文(最终)

    app = tui.make_app(handle_line)
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea); inp.text = "hi"
        await pilot.press("enter")
        await pilot.pause(); await asyncio.sleep(0.6); await pilot.pause()
        return _content_text(app)


try:
    _seg = asyncio.run(_run_segments())
    ck("逐段循环:三段正文都在", all(k in _seg for k in ("PROSE-ONE", "PROSE-TWO", "PROSE-THREE")),
       repr(_seg[-200:]))
    ck("逐段循环:出现 3 次「处理完成」(每段一次)", _seg.count("处理完成") == 3,
       "count=%d" % _seg.count("处理完成"))
    ck("逐段循环:无「正在处理中」残留(都被翻成完成)", "正在处理中" not in _seg, repr(_seg[-200:]))
    ck("逐段循环:工具横幅隐藏(无 工具1/工具2/run)", "工具1" not in _seg and "工具2" not in _seg,
       repr(_seg[-200:]))
    # 顺序:每个"处理完成"都在其对应 PROSE 之前(状态头在正文上方)
    ck("逐段循环:每段 处理完成 在其正文之前",
       _seg.find("处理完成") < _seg.find("PROSE-ONE")
       and _seg.find("PROSE-ONE") < _seg.find("PROSE-TWO") < _seg.find("PROSE-THREE"),
       repr(_seg[:200]))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("逐段循环检查无异常", False, repr(_e))


# ---- D. 前台耗时 shell 倒计时(跑超过 ~3s 才亮,结束回退"正在处理中")----
import time as _time  # noqa: E402


def _last_line(app):
    ls = [x for x in _content_text(app).split("\n") if x.strip()]
    return ls[-1] if ls else ""


# 文案单元
ck("countdown_text 含'倒计时 N 秒'+跑马灯点",
   simplest.countdown_text(600, 0) == "正在处理耗时任务,倒计时 600 秒,请稍后."
   and simplest.countdown_text(0, 2) == "正在处理耗时任务,倒计时 0 秒,请稍后...",
   repr(simplest.countdown_text(600, 0)))
ck("countdown_text 负数归零", simplest.countdown_text(-5, 0).startswith("正在处理耗时任务,倒计时 0 秒"))


async def _countdown_check():
    os.environ["WCHAT_TF"] = "0"
    app = tui.make_app(lambda *a: None)
    seq = {}
    async with app.run_test() as pilot:
        await pilot.pause()
        app._simplest_begin()
        await pilot.pause()
        seq["init"] = _last_line(app)
        # start(600) + 立即 tick(未到 3s)→ 仍是"正在处理中"(快速命令不亮)
        app._simplest_shell_start(600)
        app._simplest_tick()
        await pilot.pause()
        seq["quick"] = _last_line(app)
        # 模拟已过 5s → 显示"倒计时 595 秒"
        app._cd_start = _time.monotonic() - 5
        app._simplest_tick()
        await pilot.pause()
        seq["countdown"] = _last_line(app)
        # 结束 → 回退"正在处理中"
        app._simplest_shell_end()
        app._simplest_tick()
        await pilot.pause()
        seq["end"] = _last_line(app)
    os.environ.pop("WCHAT_TF", None)
    return seq


try:
    _sq = asyncio.run(_countdown_check())
    ck("倒计时:初始是'正在处理中'", "正在处理中" in _sq["init"], repr(_sq["init"]))
    ck("倒计时:快速命令(<3s)不亮倒计时", "正在处理中" in _sq["quick"] and "倒计时" not in _sq["quick"],
       repr(_sq["quick"]))
    ck("倒计时:超过 3s 后显示'倒计时 595 秒'(600-5)", "倒计时 595 秒" in _sq["countdown"], repr(_sq["countdown"]))
    ck("倒计时:shell 结束回退'正在处理中'", "正在处理中" in _sq["end"] and "倒计时" not in _sq["end"],
       repr(_sq["end"]))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("倒计时检查无异常", False, repr(_e))

# ---- E. 极简可点击活动折叠块:展开看思考+工具调用摘要,历史不变 ----
import threading  # noqa: E402


async def _collapsible_check():
    os.environ["WCHAT_TF"] = "0"

    def handle_line(text, emit, stream, reason):
        reason("思考甲-THINK-A")
        sys.stdout.write(" \033[36m⏺\033[0m 工具甲-TOOL-A\n")
        sys.stdout.write("   \033[2m└─ 完成 · 共 2 行\033[0m\n")
        for ch in "正文一":
            stream(ch)
        sys.stdout.write(" \033[36m⏺\033[0m 工具乙-TOOL-B\n")
        reason("思考乙-THINK-B")
        stream("正文二")

    app = tui.make_app(handle_line)
    res = {}
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea)
        inp.text = "hi"
        await pilot.press("enter")
        await pilot.pause()
        await asyncio.sleep(0.5)
        await pilot.pause()
        res["collapsed"] = _content_text(app)
        blocks = list(app.query(".activity"))
        res["n_blocks"] = len(blocks)
        res["has_arrow"] = bool(blocks) and "▸" in _content_text(app)
        if blocks:
            await pilot.click(blocks[0], offset=(0, 0))
            await pilot.pause()
            res["expanded"] = _content_text(app)
            # 点明细区(非头行)不应误收起
            try:
                await pilot.click(blocks[0], offset=(2, 2))
                await pilot.pause()
            except Exception:
                pass
            res["after_body_click"] = _content_text(app)
            await pilot.click(blocks[0], offset=(0, 0))
            await pilot.pause()
            res["collapsed2"] = _content_text(app)
        if len(blocks) > 1:
            await pilot.click(blocks[1], offset=(0, 0))
            await pilot.pause()
            res["expanded2"] = _content_text(app)
    return res


try:
    _co = asyncio.run(_collapsible_check())
    ck("折叠:2 个状态段各自成块", _co.get("n_blocks") == 2, repr(_co.get("n_blocks")))
    ck("折叠:有隐藏内容时行首有 ▸", _co.get("has_arrow") is True)
    ck("折叠:默认不显示思考/工具内容",
       all(k not in _co["collapsed"] for k in ("THINK-A", "TOOL-A", "TOOL-B", "THINK-B")),
       repr(_co["collapsed"][-200:]))
    ck("展开:显示本段思考全文", "THINK-A" in _co.get("expanded", ""), repr(_co.get("expanded", "")[-200:]))
    ck("展开:显示本段工具调用摘要", "TOOL-A" in _co.get("expanded", "")
       and "完成 · 共 2 行" in _co.get("expanded", ""), repr(_co.get("expanded", "")[-200:]))
    ck("展开:不串入别段内容", "THINK-B" not in _co.get("expanded", ""),
       repr(_co.get("expanded", "")[-200:]))
    ck("展开:点明细区不误收起", "THINK-A" in _co.get("after_body_click", ""))
    ck("再点:收起后明细再次隐藏",
       all(k not in _co.get("collapsed2", "") for k in ("THINK-A", "TOOL-A")),
       repr(_co.get("collapsed2", "")[-200:]))
    ck("第二段展开:工具乙 + 思考乙归到第二块",
       "TOOL-B" in _co.get("expanded2", "") and "THINK-B" in _co.get("expanded2", ""),
       repr(_co.get("expanded2", "")[-200:]))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("极简折叠块行为检查无异常", False, repr(_e))


async def _live_expand_check():
    os.environ["WCHAT_TF"] = "0"
    gate = threading.Event()

    def handle_line(text, emit, stream, reason):
        reason("LIVE-THINK-X")
        gate.wait(2.0)
        stream("LIVE-ANSWER")

    app = tui.make_app(handle_line)
    res = {}
    async with app.run_test() as pilot:
        try:
            await pilot.pause()
            inp = app.query_one("#input", TextArea)
            inp.text = "hi"
            await pilot.press("enter")
            await pilot.pause()
            # 等隐藏思考进入当前活动块(折叠中不可见)
            for _ in range(40):
                await pilot.pause()
                await asyncio.sleep(0.03)
                w = getattr(app, "_simplest_status", None)
                if w is not None and getattr(w, "_has_detail", False):
                    break
            w = getattr(app, "_simplest_status", None)
            res["running_head"] = _content_text(app)
            if w is not None:
                await pilot.click(w, offset=(0, 0))
                await pilot.pause()
                res["running_expanded"] = _content_text(app)
            gate.set()
            for _ in range(80):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if not getattr(app, "_busy", False):
                    break
            await pilot.pause()
            res["done"] = _content_text(app)
        finally:
            gate.set()
    return res


try:
    _lv = asyncio.run(_live_expand_check())
    ck("运行中折叠:初始不可见思考内容", "LIVE-THINK-X" not in _lv.get("running_head", ""),
       repr(_lv.get("running_head", "")[-160:]))
    ck("运行中点击:可展开实时思考", "LIVE-THINK-X" in _lv.get("running_expanded", ""),
       repr(_lv.get("running_expanded", "")[-200:]))
    ck("运行中展开后完成:头变处理完成且保持展开",
       "处理完成" in _lv.get("done", "") and "LIVE-THINK-X" in _lv.get("done", ""),
       repr(_lv.get("done", "")[-200:]))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("极简运行中展开检查无异常", False, repr(_e))


async def _history_no_fold_check():
    os.environ["WCHAT_TF"] = "0"
    app = tui.make_app(lambda *a: None)
    async with app.run_test() as pilot:
        await pilot.pause()
        msgs = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "问"},
            {"role": "assistant", "content": "答", "reasoning_content": "历史思考",
             "tool_calls": [{"id": "c1", "type": "function",
                             "function": {"name": "read_file", "arguments": "{}"}}]},
            {"role": "tool", "content": "历史工具结果", "tool_call_id": "c1"},
        ]
        app._mount_history(msgs, "")
        await pilot.pause()
        return _content_text(app), len(list(app.query(".activity")))


try:
    _ht, _hn = asyncio.run(_history_no_fold_check())
    ck("历史加载不新增折叠块(保持现状)", _hn == 0, repr(_hn))
    ck("历史回看只保留对话正文(思考/工具调用/工具结果不展示)",
       "❯ 问" in _ht and "答" in _ht
       and all(x not in _ht for x in ("历史思考", "历史工具结果", "read_file", "tool →")),
       repr(_ht[-160:]))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("历史不变检查无异常", False, repr(_e))


# ---- E2. 展开明细按真实调用顺序交错,且思考只展示一行(后续行丢弃) ----
async def _order_trunc_check():
    os.environ["WCHAT_TF"] = "0"

    def handle_line(text, emit, stream, reason):
        reason("第一段思考-ORD-1\n第二行不该显示-DROP-1\n第三行-DROP-2")
        sys.stdout.write(" \033[36m⏺\033[0m 工具甲-TOOL-ORD-A\n")
        sys.stdout.write("   \033[2m└─ 完成 · 共 1 行\033[0m\n")
        reason("第二段思考-ORD-2\n丢弃-DROP-3")
        sys.stdout.write(" \033[36m⏺\033[0m 工具乙-TOOL-ORD-B\n")
        stream("ORDER-ANSWER")

    app = tui.make_app(handle_line)
    res = {}
    async with app.run_test() as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea)
        inp.text = "hi"
        await pilot.press("enter")
        await pilot.pause()
        await asyncio.sleep(0.4)
        await pilot.pause()
        blocks = list(app.query(".activity"))
        res["n"] = len(blocks)
        if blocks:
            await pilot.click(blocks[0], offset=(0, 0))
            await pilot.pause()
            res["txt"] = _content_text(app)
    return res


try:
    _ot = asyncio.run(_order_trunc_check())
    _t = _ot.get("txt", "")
    ck("顺序:思考/工具在同块内按真实顺序交错",
       _ot.get("n") == 1
       and _t.find("ORD-1") >= 0
       and _t.find("ORD-1") < _t.find("TOOL-ORD-A") < _t.find("ORD-2") < _t.find("TOOL-ORD-B"),
       repr(_t[-300:]))
    ck("顺序:思考只展示一行(省略号 + 后续行丢弃)",
       "ORD-1…" in _t and "ORD-2…" in _t
       and all(x not in _t for x in ("DROP-1", "DROP-2", "DROP-3")),
       repr(_t[-300:]))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("顺序/一行思考检查无异常", False, repr(_e))


# ---- E3. 展开后工具/思考都强制一行(对齐 tf=1,绝不折行;含 scrollbar slack) ----
async def _line_fit_check():
    os.environ["WCHAT_TF"] = "0"

    def handle_line(text, emit, stream, reason):
        reason("THINK-LONG " + "思考很长" * 80 + "\nSECOND-LINE-DROPPED")
        sys.stdout.write(" \033[36m⏺\033[0m shell · 限时120秒 · " + "command-arg " * 60 + "\n")
        sys.stdout.write("   \033[2m└─ 完成 · 共 1 行\033[0m\n")
        sys.stdout.write(" \033[36m⏺\033[0m read_file · {\"path\":\"/x\"}\n")
        sys.stdout.write("   \033[2m└─ 已读取 /x(2 行)\033[0m\n")
        stream("FIT-ANSWER")

    app = tui.make_app(handle_line)
    res = {}
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea)
        inp.text = "hi"
        await pilot.press("enter")
        await pilot.pause()
        await asyncio.sleep(0.4)
        await pilot.pause()
        blocks = list(app.query(".activity"))
        if blocks:
            await pilot.click(blocks[0], offset=(0, 0))
            await pilot.pause()
            w = blocks[0]
            plain = w.content.plain if hasattr(w.content, "plain") else str(w.content)
            res["lines"] = plain.splitlines()
            res["height"] = w.size.height
            res["width"] = w.size.width
    return res


try:
    from wchat_py.render import display_width as _dw  # noqa: E402
    _lf = asyncio.run(_line_fit_check())
    _lines = _lf.get("lines", [])
    ck("一行不折:展开块高 == 可见行数 + 明细框上下边框2(无折行)",
       bool(_lines) and _lf.get("height") == len(_lines) + 2,
       "height=%r lines=%r" % (_lf.get("height"), _lines))
    ck("一行不折:每行显示宽度不超过控件宽度",
       bool(_lines) and all(_dw(x) <= _lf.get("width", 0) for x in _lines),
       "width=%r max=%r" % (_lf.get("width"),
                            max((_dw(x) for x in _lines), default=0)))
    ck("一行不折:思考/两个工具块各一行(共 8 行含 2 个空行)",
       len(_lines) == 8, repr(_lines))
    ck("一行不折:思考后续行仍被丢弃", all("SECOND-LINE-DROPPED" not in x for x in _lines),
       repr(_lines))
    ck("间距:思考与工具块之间、两个工具块之间各留一空行(tf=1 同款)",
       len(_lines) == 8 and _lines[2] == "" and _lines[5] == ""
       and "shell" in _lines[3] and "完成" in _lines[4]
       and "read_file" in _lines[6] and "已读取" in _lines[7],
       repr(_lines))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("一行不折检查无异常", False, repr(_e))


# 真正走 Rich/Textual 的屏幕渲染(SVG)而不只是读 .content：
# 曾因 ActivityBlock 误覆盖 Textual 内部方法 _render_content，导致真终端整块不画(用户实报白屏)。
async def _actual_render_check():
    os.environ["WCHAT_TF"] = "0"
    gate = threading.Event()

    def handle_line(text, emit, stream, reason):
        reason("THINK-SCREEN")
        gate.wait(2.0)
        stream("ANSWER-SCREEN")

    app = tui.make_app(handle_line)
    res = {}
    async with app.run_test(size=(80, 24)) as pilot:
        try:
            await pilot.pause()
            inp = app.query_one("#input", TextArea)
            inp.text = "hi"
            await pilot.press("enter")
            await pilot.pause()
            for _ in range(40):
                await pilot.pause()
                await asyncio.sleep(0.03)
                w = getattr(app, "_simplest_status", None)
                if w is not None:
                    break
            await pilot.pause()
            await asyncio.sleep(0.15)
            await pilot.pause()
            res["running_svg"] = app.export_screenshot()
            gate.set()
            for _ in range(80):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if not getattr(app, "_busy", False):
                    break
            await pilot.pause()
            res["done_svg"] = app.export_screenshot()
        finally:
            gate.set()
    return res


def _svg_plain(svg):
    """从 Textual export_screenshot 的 SVG 里抽回屏幕文字(逐字符带样式时被拆成多段)。"""
    import html as _html
    import re as _re
    return _html.unescape("".join(_re.findall(r"<text[^>]*>([^<]*)</text>", svg or "")))


try:
    _rs = asyncio.run(_actual_render_check())
    _run_txt = _svg_plain(_rs.get("running_svg", ""))
    _done_txt = _svg_plain(_rs.get("done_svg", ""))
    ck("真实渲染:运行中状态块真的画到屏幕上", "正在处理中" in _run_txt,
       "屏幕文字=%r" % _run_txt[:160])
    ck("真实渲染:完成后的状态头与正文都上屏",
       "处理完成" in _done_txt and "ANSWER-SCREEN" in _done_txt,
       "屏幕文字=%r" % _done_txt[:200])
    ck("真实渲染:折叠态思考文本不画到屏幕上",
       "THINK-SCREEN" not in _done_txt, "思考内容泄漏到屏幕")
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("真实屏幕渲染检查无异常", False, repr(_e))

# ---- E4. 展开高度最高 15 行;超出明细区可滚动(头行固定),折叠不占位 ----
async def _height_scroll_check():
    os.environ["WCHAT_TF"] = "0"

    def handle_line(text, emit, stream, reason):
        sys.stdout.write("\n".join("LONG-%02d" % i for i in range(30)) + "\n")
        stream("SCROLL-ANSWER")

    app = tui.make_app(handle_line)
    res = {}
    async with app.run_test(size=(160, 30)) as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea)
        inp.text = "hi"
        await pilot.press("enter")
        await pilot.pause()
        await asyncio.sleep(0.4)
        await pilot.pause()
        blocks = list(app.query(".activity"))
        res["n"] = len(blocks)
        if not blocks:
            return res
        w = blocks[0]
        res["collapsed_h"] = w.region.height
        await pilot.click(w, offset=(0, 0))
        await pilot.pause()
        await pilot.pause()
        w = list(app.query(".activity"))[0]
        res["expanded_h"] = w.region.height
        res["expanded_content_h"] = w.size.height
        res["expanded_w"] = w.region.width
        res["head_h"] = w._head_widget.size.height
        res["detail_h"] = w._detail_scroll.size.height
        try:
            res["border_top"] = str(w.styles.border_top[0])
        except Exception:
            res["border_top"] = ""
        try:
            res["detail_border_top"] = str(w._detail_scroll.styles.border_top[0])
        except Exception:
            res["detail_border_top"] = ""
        res["head_y"] = w._head_widget.region.y
        res["detail_y"] = w._detail_scroll.region.y
        res["detail_virtual_h"] = w._detail_scroll.virtual_size.height
        res["max_scroll"] = w._detail_scroll.max_scroll_y
        res["scroll_color"] = str(w._detail_scroll.styles.scrollbar_color)
        res["logical_lines"] = len(w.content.plain.splitlines())
        res["before_svg"] = _svg_plain(app.export_screenshot())
        # 模拟鼠标滚轮向下(明细区自身处理,不到外层 #content)
        from textual import events as _ev
        for _ in range(12):
            ev = _ev.MouseScrollDown(w._detail_scroll, 10, 6, 0, 1, 0, False, False, False)
            w._detail_scroll._on_mouse_scroll_down(ev)
            await pilot.pause()
        res["scroll_y"] = w._detail_scroll.scroll_y
        res["after_svg"] = _svg_plain(app.export_screenshot())
        # 滚到底后头行仍固定可见,再点头行可收起
        await pilot.click(w, offset=(0, 0))
        await pilot.pause()
        await pilot.pause()
        w = list(app.query(".activity"))[0]
        res["collapsed2_h"] = w.size.height
        res["collapsed2_svg"] = _svg_plain(app.export_screenshot())
    return res


try:
    _hs = asyncio.run(_height_scroll_check())
    ck("限高:长明细折叠态仍只占 1 行", _hs.get("collapsed_h") == 1, repr(_hs.get("collapsed_h")))
    ck("限高:头行在框外(1行)+ 明细 stream box(内容14+边框2)= 总高17",
       _hs.get("expanded_h") == 17 and _hs.get("expanded_content_h") == 17
       and _hs.get("head_h") == 1 and _hs.get("detail_h") == 14
       and _hs.get("border_top") in ("", "none", "None"),
       repr((_hs.get("expanded_h"), _hs.get("expanded_content_h"),
             _hs.get("head_h"), _hs.get("detail_h"), _hs.get("border_top"))))
    ck("stream box 只包明细:头行在上方、明细框有 round 边框",
       _hs.get("detail_border_top") == "round"
       and _hs.get("head_y", 0) < _hs.get("detail_y", 0),
       repr((_hs.get("head_y"), _hs.get("detail_y"), _hs.get("detail_border_top"))))
    ck("限宽:展开态宽度上限 96 列(宽屏不铺满内容区)",
       _hs.get("expanded_w") == 96, repr(_hs.get("expanded_w")))
    ck("滚动条:明细区用与内容区一致的中性灰(#4a4a4a),不再紫色抢眼",
       "74, 74, 74" in _hs.get("scroll_color", "")
       and "189, 147, 249" not in _hs.get("scroll_color", ""),
       repr(_hs.get("scroll_color")))
    ck("限高:明细内容超出可视高度(可滚动)",
       _hs.get("detail_virtual_h", 0) > 14 and _hs.get("max_scroll", 0) > 0
       and _hs.get("logical_lines", 0) == 31,
       repr((_hs.get("detail_virtual_h"), _hs.get("max_scroll"), _hs.get("logical_lines"))))
    ck("限高:初始只显示前 14 行明细,末行尚未露出",
       "LONG-00" in _hs.get("before_svg", "") and "LONG-13" in _hs.get("before_svg", "")
       and "LONG-29" not in _hs.get("before_svg", ""),
       repr(_hs.get("before_svg", "")[-200:]))
    ck("滚动:滚轮向下后滚到后续内容,头行仍固定可见",
       _hs.get("scroll_y", 0) > 0 and "LONG-29" in _hs.get("after_svg", "")
       and "处理完成" in _hs.get("after_svg", ""),
       repr((_hs.get("scroll_y"), _hs.get("after_svg", "")[:160])))
    ck("滚动后仍可点头收起,收起只占 1 行且明细不显示",
       _hs.get("collapsed2_h") == 1 and "LONG-29" not in _hs.get("collapsed2_svg", ""),
       repr((_hs.get("collapsed2_h"), _hs.get("collapsed2_svg", "")[-160:])))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("限高/滚动检查无异常", False, repr(_e))

# ---- E5. 运行中展开后实时输出自动跟随到底部;用户上滚暂停,回底恢复 ----
async def _live_autoscroll_check():
    os.environ["WCHAT_TF"] = "0"
    ev_batch1 = threading.Event()
    ev_batch2 = threading.Event()
    ev_finish = threading.Event()

    def handle_line(text, emit, stream, reason):
        sys.stdout.write("\n".join("AUTO-%02d" % i for i in range(25)) + "\n")
        ev_batch1.wait(3.0)
        sys.stdout.write("\n".join("AUTO-%02d" % i for i in range(25, 35)) + "\n")
        ev_batch2.wait(3.0)
        sys.stdout.write("\n".join("AUTO-%02d" % i for i in range(35, 40)) + "\n")
        ev_finish.wait(3.0)
        stream("AUTO-SCROLL-ANSWER")

    app = tui.make_app(handle_line)
    res = {}
    async with app.run_test(size=(120, 30)) as pilot:
        try:
            await pilot.pause()
            inp = app.query_one("#input", TextArea)
            inp.text = "hi"
            await pilot.press("enter")
            w = None
            for _ in range(120):
                await pilot.pause()
                await asyncio.sleep(0.03)
                w = getattr(app, "_simplest_status", None)
                if w is not None and getattr(w, "_has_detail", False):
                    break
            res["live_before"] = getattr(w, "_live", None)
            await pilot.click(w, offset=(0, 0))
            for _ in range(30):
                await pilot.pause()
                if w._expanded and w._detail_scroll.max_scroll_y > 0:
                    break
            await pilot.pause()
            d = w._detail_scroll
            res["scroll_after_expand"] = d.scroll_y
            res["max_after_expand"] = d.max_scroll_y
            res["svg_after_expand"] = _svg_plain(app.export_screenshot())
            # 用户手动滚到顶部 → 新输出到来时不应被强行拉回底部
            d.scroll_home(animate=False)
            await pilot.pause()
            max0 = d.max_scroll_y
            res["at_top"] = d.scroll_y == 0
            ev_batch1.set()
            for _ in range(120):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if d.max_scroll_y > max0:
                    break
            await pilot.pause()
            res["scroll_while_up"] = d.scroll_y
            res["max_after_batch1"] = d.max_scroll_y
            # 滚回底部 → 后续输出恢复自动跟随
            d.scroll_end(animate=False)
            for _ in range(30):
                await pilot.pause()
                if d.scroll_y >= d.max_scroll_y - 1:
                    break
            max1 = d.max_scroll_y
            ev_batch2.set()
            for _ in range(120):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if d.max_scroll_y > max1:
                    break
            for _ in range(40):
                await pilot.pause()
                if d.scroll_y >= d.max_scroll_y - 1:
                    break
            await pilot.pause()
            res["scroll_follow"] = d.scroll_y
            res["max_after_batch2"] = d.max_scroll_y
            res["svg_follow"] = _svg_plain(app.export_screenshot())
            ev_finish.set()
            for _ in range(120):
                await pilot.pause()
                await asyncio.sleep(0.03)
                if not getattr(app, "_busy", False):
                    break
            await pilot.pause()
            res["live_after_done"] = getattr(w, "_live", None)
            res["expanded_after_done"] = getattr(w, "_expanded", None)
            res["scroll_after_done"] = d.scroll_y
            res["max_after_done"] = d.max_scroll_y
        finally:
            ev_batch1.set(); ev_batch2.set(); ev_finish.set()
    return res


try:
    _au = asyncio.run(_live_autoscroll_check())
    ck("自动滚底:运行中展开立即滚到最底部(看到最新输出而非开头)",
       _au.get("live_before") is True
       and _au.get("max_after_expand", 0) > 0
       and _au.get("scroll_after_expand") == _au.get("max_after_expand")
       and "AUTO-24" in _au.get("svg_after_expand", "")
       and "AUTO-00" not in _au.get("svg_after_expand", ""),
       repr((_au.get("scroll_after_expand"), _au.get("max_after_expand"),
             _au.get("svg_after_expand", "")[:220])))
    ck("自动滚底:用户上滚后新输出不抢滚动位置",
       _au.get("at_top") is True and _au.get("scroll_while_up") == 0
       and _au.get("max_after_batch1", 0) > _au.get("max_after_expand", 0),
       repr((_au.get("scroll_while_up"), _au.get("max_after_batch1"),
             _au.get("max_after_expand"))))
    ck("自动滚底:滚回底部后新输出恢复跟随,最新行可见",
       _au.get("max_after_batch2", 0) > _au.get("max_after_batch1", 0)
       and _au.get("scroll_follow") == _au.get("max_after_batch2")
       and "AUTO-39" in _au.get("svg_follow", ""),
       repr((_au.get("scroll_follow"), _au.get("max_after_batch2"),
             _au.get("svg_follow", "")[-200:])))
    ck("自动滚底:处理完成后保持展开且停在底部(不跳回顶部)",
       _au.get("live_after_done") is False
       and _au.get("expanded_after_done") is True
       and _au.get("scroll_after_done") == _au.get("max_after_done"),
       repr((_au.get("live_after_done"), _au.get("expanded_after_done"),
             _au.get("scroll_after_done"), _au.get("max_after_done"))))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("实时自动滚底检查无异常", False, repr(_e))

# ---- F. Ctrl+C 打断:活动块标题=「任务中断」,不残留「正在中断本轮…」 ----
async def _interrupt_ui_check(stream_partial=False):
    os.environ["WCHAT_TF"] = "0"
    from wchat_py import cancel as _cmod
    _cmod.clear()

    def handle_line(text, emit, stream, reason):
        sys.stdout.write("[工具] long-task\n")
        sys.stdout.flush()
        if stream_partial:
            stream("PARTIAL-ANSWER")
        for _ in range(300):
            if _cmod.cancelled():
                break
            _time.sleep(0.02)
        _time.sleep(0.25)          # 留出 UI 展示「正在中断本轮…」的采样窗口
        sys.stdout.write("\n⏹ 已中断。本轮已完成的部分已保留 3 条,可直接补充后继续(-q 可退出)\n\n")
        sys.stdout.flush()

    app = tui.make_app(handle_line)
    res = {}
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        inp = app.query_one("#input", TextArea)
        inp.text = "hi"
        await pilot.press("enter")
        for _ in range(100):
            await pilot.pause()
            await asyncio.sleep(0.02)
            if app._simplest_status is not None and (not stream_partial or "PARTIAL-ANSWER" in _content_text(app)):
                break
        await pilot.pause()
        app.action_ctrl_c()
        await pilot.pause()
        await asyncio.sleep(0.05)
        await pilot.pause()
        res["during"] = _content_text(app)
        for _ in range(150):
            await pilot.pause()
            await asyncio.sleep(0.02)
            if not getattr(app, "_busy", False):
                break
        await pilot.pause()
        await pilot.pause()
        res["after"] = _content_text(app)
        blocks = list(app.query(".activity"))
        res["n_blocks"] = len(blocks)
        if blocks:
            blk = blocks[-1]
            res["live_after"] = getattr(blk, "_live", None)
            res["interrupted_flag"] = getattr(blk, "_interrupted", None)
            try:
                await pilot.click(blk, offset=(0, 0))
                await pilot.pause(); await pilot.pause()
            except Exception:
                try:
                    blk.on_click(type("Ev", (), {"stop": lambda s: None, "y": 0})())
                except Exception:
                    pass
            res["expanded"] = _content_text(app)
    _cmod.clear()
    return res


try:
    _iu = asyncio.run(_interrupt_ui_check(stream_partial=False))
    ck("中断:活动块状态头变「任务中断」,不再显示「处理完成」",
       "任务中断" in _iu.get("after", "") and "处理完成" not in _iu.get("after", "")
       and _iu.get("interrupted_flag") is True and _iu.get("live_after") is False,
       repr((_iu.get("after", "")[-200:], _iu.get("interrupted_flag"), _iu.get("live_after"))))
    ck("中断:内容区不再残留「正在中断本轮…」临时提示",
       "正在中断本轮" in _iu.get("during", "")
       and "正在中断本轮" not in _iu.get("after", ""),
       repr((_iu.get("during", "")[-160:], _iu.get("after", "")[-160:])))
    ck("中断:打断说明仍保留在活动明细中(展开可见『已中断』)",
       "已中断" in _iu.get("expanded", ""), repr(_iu.get("expanded", "")[-240:]))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("中断 UI 检查无异常", False, repr(_e))


try:
    _iup = asyncio.run(_interrupt_ui_check(stream_partial=True))
    ck("流式正文已开始后中断:当前活动块仍改为「任务中断」(不误留处理完成)",
       "PARTIAL-ANSWER" in _iup.get("after", "")
       and "任务中断" in _iup.get("after", "")
       and "处理完成" not in _iup.get("after", "")
       and "正在中断本轮" not in _iup.get("after", ""),
       repr(_iup.get("after", "")[-240:]))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("流式正文中断 UI 检查无异常", False, repr(_e))


print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
sys.exit(0 if F == 0 else 1)