#!/usr/bin/env python3
"""后台进程台账 + TUI 后台栏闸门(全离线)。

守:
  1. run_in_background 启动的进程登记进本会话台账;点停止/request_stop 用 killpg
     收掉整棵进程树,并 poll 收割(无僵尸);
  2. 进程自己退出 → poll 自动移除;
  3. kill_all 收掉忽略 SIGTERM 的进程(SIGTERM→宽限→SIGKILL),退出清理生效;
  4. TUI #bgbar:无进程隐藏不占高;有进程显示命令/PID/状态/×;点 × 停止,
     点非 × 区域不误停;多进程各自一行;
  5. toolrun 的后台分支真的登记台账;
  6. 退出事件带 log/duration/rc,按类型 drain 不吞 user_stopped;
  7. TUI 空闲时自然退出自动发起通知轮;忙时不并发;手动停止不触发;
     WCHAT_BG_NOTIFY=0 关闭;WCHAT_BG_NOTIFY_MAX 链上限;用户输入重置计数;
  8. auto 签字面板标明后台通知规则。
"""
import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.environ["WCHAT_NO_SETUP"] = "1"
os.environ["WCHAT_API_LOG"] = "0"


def _has_textual(exe=None):
    try:
        if exe is None:
            import textual  # noqa: F401
            return True
        return subprocess.run([exe, "-c", "import textual"],
                              capture_output=True, timeout=30).returncode == 0
    except Exception:
        return False


if not _has_textual():
    if not os.environ.get("WCHAT_TUI_REEXEC"):
        for _exe in (os.environ.get("WCHAT_TUI_PY"),
                     os.path.expanduser("~/.ct/venv/bin/python"),
                     os.path.join(REPO, ".scratch", "tui_venv", "bin", "python")):
            if _exe and os.path.exists(_exe) and _has_textual(_exe):
                os.environ["WCHAT_TUI_REEXEC"] = "1"
                os.execv(_exe, [_exe, os.path.abspath(__file__)] + sys.argv[1:])
    print("SKIP: textual 未安装且找不到带 textual 的解释器")
    print("RESULT total=0 pass=0 fail=0")
    sys.exit(77)

from wchat_py import bgproc, tui  # noqa: E402
from textual.widgets import Static, TextArea  # noqa: E402
from textual.containers import VerticalScroll  # noqa: E402

P = F = 0
_LOGS = []


def ck(name, ok, detail=""):
    global P, F
    if ok:
        P += 1
        print("  ok   %s" % name)
    else:
        F += 1
        print("  FAIL %s%s" % (name, (": " + str(detail)) if detail else ""))


def spawn(cmd, label=None):
    fd, log = tempfile.mkstemp(prefix="bg_gate_")
    os.close(fd)
    _LOGS.append(log)
    with open(log, "ab") as lf:
        p = subprocess.Popen(["bash", "-c", cmd], stdin=subprocess.DEVNULL,
                             stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
    ident = bgproc.register(p, label if label is not None else cmd, log)
    return ident, p, log


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def wait_gone(pids, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if not any(pid_alive(x) for x in pids):
            return True
        time.sleep(0.04)
    return not any(pid_alive(x) for x in pids)


def cleanup_all():
    try:
        bgproc.kill_all(grace=0.2)
    except Exception:
        pass
    for p in _LOGS:
        try:
            os.unlink(p)
        except OSError:
            pass


print("=== 1. 台账:登记/查看/点停止收进程组/收割 ===")
bgproc.reset_for_tests()
childf = tempfile.mktemp(prefix="bg_child_")
ident, p, _log = spawn("sleep 41 & echo $! > %s; wait" % childf, label="my-service")
for _ in range(50):
    if os.path.exists(childf) and open(childf).read().strip():
        break
    time.sleep(0.03)
child = int(open(childf).read().strip()) if os.path.exists(childf) else 0
try:
    os.unlink(childf)
except OSError:
    pass
snap = bgproc.snapshot()
ck("登记后 snapshot 可见", len(snap) == 1 and snap[0]["id"] == ident
   and snap[0]["command"] == "my-service" and snap[0]["status"] == "running", snap)
ck("进程真的活着(bash + 子 sleep)", pid_alive(p.pid) and child > 0 and pid_alive(child),
   (p.pid, child))
ck("request_stop 返回 True", bgproc.request_stop(ident) is True)
gone = False
_end = time.time() + 3.0
while time.time() < _end:
    bgproc.poll()
    if not pid_alive(p.pid) and not pid_alive(child):
        gone = True
        break
    time.sleep(0.04)
ck("停止后父进程与子进程都被收掉(killpg 覆盖整组)", gone, (pid_alive(p.pid), pid_alive(child)))
for _ in range(40):
    if not bgproc.poll():
        break
    time.sleep(0.05)
ck("停止后 poll 自动移出台账并已收割", bgproc.snapshot() == [] and p.returncode is not None,
   (bgproc.snapshot(), p.returncode))
ck("已不存在的 id 再停返回 False", bgproc.request_stop(ident) is False)
_ev1 = bgproc.drain_events()
ck("用户停止产生 user_stopped 事件(含 id/PID/命令,供模型感知)",
   len(_ev1) == 1 and _ev1[0]["kind"] == "user_stopped"
   and _ev1[0]["id"] == ident and _ev1[0]["pid"] == p.pid
   and _ev1[0]["command"] == "my-service", _ev1)

print("=== 2. 进程自己退出 → poll 自动移除 ===")
ident2, p2, _l2 = spawn("exit 0")
for _ in range(40):
    bgproc.poll()
    if not bgproc.snapshot():
        break
    time.sleep(0.05)
ck("自然退出后 snapshot 为空且已收割", bgproc.snapshot() == [] and p2.returncode == 0,
   (bgproc.snapshot(), p2.returncode))
_ev2 = bgproc.drain_events()
ck("自然退出产生 exited 事件(含退出码)",
   len(_ev2) == 1 and _ev2[0]["kind"] == "exited"
   and _ev2[0]["pid"] == p2.pid and _ev2[0]["rc"] == 0, _ev2)

print("=== 3. kill_all:忽略 TERM 的进程也会被 SIGKILL 收掉 ===")
ident3, p3, _l3 = spawn("trap '' TERM; sleep 42")
time.sleep(0.25)
ck("忽略 TERM 进程已运行", pid_alive(p3.pid), p3.pid)
left = bgproc.kill_all(grace=0.2)
ck("kill_all 返回 0 残留", left == 0, left)
ck("忽略 TERM 的进程已被收掉", wait_gone([p3.pid], 2.0), pid_alive(p3.pid))
ck("kill_all 后台账为空", bgproc.snapshot() == [], bgproc.snapshot())

print("=== 4. toolrun 后台分支登记台账 ===")
os.environ["WCHAT_AUTO_LOG"] = "0"
_alog = tempfile.mktemp(prefix="bg_audit_")
os.environ["AUTO_AUDIT_LOG"] = _alog
from wchat_py import toolrun as TR  # noqa: E402
_orig_seam = TR._seam
class _ApproveSeam:
    def _auth_think(self, cmd):
        return ("Y", "")
    def _shell_approved(self, cmd, strict=False, reason=""):
        return True
    def _bump_auto(self):
        pass
TR._seam = lambda: _ApproveSeam()
try:
    out = TR._run_tool("run_shell_command",
                       json.dumps({"command": "sleep 43", "run_in_background": True,
                                   "reason": "bg-gate"}))
finally:
    TR._seam = _orig_seam
    os.environ.pop("WCHAT_AUTO_LOG", None)
    os.environ.pop("AUTO_AUDIT_LOG", None)
    try:
        os.unlink(_alog)
    except OSError:
        pass
ck("工具返回后台启动 PID 与日志", "服务已在后台启动" in (out or "") and "PID" in (out or ""), out[:120])
ck("后台返回文案不再教模型 tail -f 轮询,并告知空闲自动通知与不要 sleep",
   "用 shell 工具执行 tail -f" not in (out or "")
   and "不要用 sleep" in (out or "") and "自动发起一轮通知" in (out or ""),
   out[:400])
_snaps = bgproc.snapshot()
ck("toolrun 起后台后台账有该项且命令正确",
   len(_snaps) == 1 and _snaps[0]["command"] == "sleep 43"
   and str(_snaps[0]["pid"]) in (out or ""), _snaps)
bgproc.kill_all(grace=0.2)

print("=== 5. TUI #bgbar:隐藏/显示/点击×停止/点空白不误停 ===")


async def _tui_check():
    os.environ["WCHAT_TF"] = "0"
    bgproc.reset_for_tests()
    # 先确认无进程:栏存在但隐藏(0 高)
    app = tui.make_app(lambda *a: None)
    res = {}
    def _txt(w):
        c = getattr(w, "content", "")
        return getattr(c, "plain", str(c))

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        bar = app.query_one("#bgbar")
        head = bar.query_one("#bghead", Static)
        body = bar.query_one("#bgbody", Static)
        res["hidden_h"] = bar.region.height
        res["hidden_disp"] = str(bar.styles.display)
        ident4, p4, _l4 = spawn("sleep 44", label="npm run dev -- --port 3000")
        ident5, p5, _l5 = spawn("sleep 45", label="python3 -m http.server 8080")
        for _ in range(50):
            await pilot.pause()
            await asyncio.sleep(0.03)
            app._bg_refresh()
            if bar.has_class("shown"):
                break
        await pilot.pause()
        res["shown"] = bar.has_class("shown")
        res["txt_collapsed"] = _txt(head)
        res["h_collapsed"] = bar.region.height
        res["rows_collapsed"] = list(getattr(bar, "_rows", []))
        res["body_collapsed_disp"] = str(body.styles.display)
        res["body_collapsed_h"] = body.region.height
        # 默认折叠:点一下头行才展开
        await pilot.click(head, offset=(0, 0))
        await pilot.pause()
        await pilot.pause()
        res["h_expanded"] = bar.region.height
        res["txt_expanded"] = _txt(head)
        res["body_txt_expanded"] = _txt(body)
        res["head_region"] = head.region
        res["body_region"] = body.region
        res["body_border"] = str(body.styles.border_top[0])
        res["body_disp"] = str(body.styles.display)
        res["rows_expanded"] = list(getattr(bar, "_rows", []))
        # 点第一行明细的空白(命令开头,非 ×)不应停止
        await pilot.click(body, offset=(3, 1))
        await pilot.pause()
        res["after_blank"] = [x["id"] for x in bgproc.snapshot()]
        # 点第一行进程的 × (body 内第 1 行内容 = offset y=1) 应立即停止该进程(仅第一个)
        x0 = res["rows_expanded"][0][1] if res["rows_expanded"] else 0
        await pilot.click(body, offset=(x0, 1))
        await pilot.pause()
        for _ in range(80):
            await pilot.pause()
            await asyncio.sleep(0.03)
            app._bg_refresh()
            if len(bgproc.snapshot()) < 2:
                break
        await pilot.pause()
        res["after_x"] = [x["id"] for x in bgproc.snapshot()]
        res["txt_after_x"] = _txt(head)
        res["body_txt_after_x"] = _txt(body)
        res["h_after_x"] = bar.region.height
        res["p4_alive"] = pid_alive(p4.pid)
        res["p5_alive"] = pid_alive(p5.pid)
        # 停掉余下进程 → 自动隐藏且重置为折叠态
        bgproc.request_stop(ident5)
        for _ in range(80):
            await pilot.pause()
            await asyncio.sleep(0.03)
            app._bg_refresh()
            if not bgproc.snapshot():
                break
        app._bg_refresh(force=True)
        await pilot.pause()
        res["hidden_again"] = (not bar.has_class("shown")) and bar.region.height == 0
        res["expanded_reset"] = getattr(bar, "_expanded", None) is False
        # 再起一个 → 仍默认折叠
        ident7, p7, _l7 = spawn("sleep 45", label="third-service")
        for _ in range(50):
            await pilot.pause()
            await asyncio.sleep(0.03)
            app._bg_refresh()
            if bar.has_class("shown"):
                break
        await pilot.pause()
        res["txt_third"] = _txt(head)
        res["h_third"] = bar.region.height
        bgproc.request_stop(ident7)
        for _ in range(80):
            await pilot.pause()
            await asyncio.sleep(0.03)
            app._bg_refresh()
            if not bgproc.snapshot():
                break
    return res

try:
    _r = asyncio.run(_tui_check())
    ck("无进程时 #bgbar 隐藏且高 0", _r["hidden_h"] == 0, _r["hidden_h"])
    ck("有进程时默认折叠成一行计数(无框、不展示命令/×)",
       _r["shown"] is True and _r["h_collapsed"] == 1
       and "▸ 2 个 Shell" in _r["txt_collapsed"]
       and "npm run dev" not in _r["txt_collapsed"]
       and "×" not in _r["txt_collapsed"]
       and _r["rows_collapsed"] == []
       and _r["body_collapsed_h"] == 0 and _r["body_collapsed_disp"] == "none",
       (_r["h_collapsed"], _r["txt_collapsed"], _r["body_collapsed_disp"]))
    ck("点击头行才展开:头行在框外 + 明细框内每进程一行(命令/PID/×)",
       _r["h_expanded"] == 5 and "▾ 2 个 Shell" in _r["txt_expanded"]
       and "npm run dev -- --port 3000" in _r["body_txt_expanded"]
       and "python3 -m http.server 8080" in _r["body_txt_expanded"]
       and "PID" in _r["body_txt_expanded"] and "×" in _r["body_txt_expanded"]
       and "运行中" not in _r["body_txt_expanded"]
       and _r["body_border"] == "round" and _r["body_disp"] == "block",
       (_r["h_expanded"], _r["txt_expanded"], _r["body_txt_expanded"], _r["body_border"]))
    ck("头行在框外(头底 <= 框顶),框宽 ≤96",
       _r["head_region"].bottom <= _r["body_region"].y
       and _r["body_region"].width <= 96,
       (_r["head_region"], _r["body_region"]))
    ck("展开后点普通明细空白不误停", len(_r["after_blank"]) == 2, _r["after_blank"])
    ck("点第一行进程 × 只停第一个,余下仍保持展开",
       len(_r["after_x"]) == 1 and _r["after_x"][0].endswith("-2")
       and _r["h_after_x"] == 4
       and "1 个 Shell" in _r["txt_after_x"]
       and "python3 -m http.server" in _r["body_txt_after_x"],
       (_r["after_x"], _r["h_after_x"], _r["txt_after_x"], _r["body_txt_after_x"]))
    ck("被点停止的进程真死了,另一个还活着",
       _r["p4_alive"] is False and _r["p5_alive"] is True,
       (_r["p4_alive"], _r["p5_alive"]))
    ck("停完最后一个后 #bgbar 自动隐藏且重置折叠态",
       _r["hidden_again"] is True and _r["expanded_reset"] is True,
       (_r["hidden_again"], _r.get("expanded_reset")))
    ck("再次出现后台进程仍默认折叠(不自动展开)",
       _r["h_third"] == 1 and "third-service" not in _r["txt_third"]
       and "▸ 1 个 Shell" in _r["txt_third"],
       (_r["h_third"], _r["txt_third"]))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("TUI #bgbar 检查无异常", False, repr(_e))

async def _tui_cap_check():
    """展开态限高/限宽:>6 个任务只显示前 6 + 还有 N 个;宽屏框 max-width 96 不铺满。"""
    procs = [{"id": "cap-%d" % i, "pid": 9000 + i,
              "status": "stopping" if i == 1 else "running",
              "command": "sleep %d; echo task-%d" % (i, i)} for i in range(1, 9)]
    orig = bgproc.snapshot
    bgproc.snapshot = lambda: list(procs)
    try:
        app = tui.make_app(lambda *a: None)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            app._bg_refresh(force=True)
            await pilot.pause()
            bar = app.query_one("#bgbar")
            head = bar.query_one("#bghead", Static)
            body = bar.query_one("#bgbody", Static)
            await pilot.click(head, offset=(0, 0))
            await pilot.pause()
            await pilot.pause()
            c = getattr(body, "content", "")
            txt = getattr(c, "plain", str(c))
            out = {
                "h": bar.region.height,
                "w": body.region.width,
                "right": body.region.right,
                "screen_w": app.screen.size.width,
                "txt": txt,
                "rows": len(getattr(bar, "_rows", [])),
            }
            await pilot.click(head, offset=(0, 0))
            await pilot.pause()
            await pilot.pause()
            out["h_collapsed_again"] = bar.region.height
            out["body_disp_again"] = str(body.styles.display)
            out["head_again"] = getattr(getattr(head, "content", ""), "plain",
                                       str(getattr(head, "content", "")))
            return out
    finally:
        bgproc.snapshot = orig


try:
    _cap = asyncio.run(_tui_cap_check())
    ck("展开态超过 6 个任务:只显示前 6 行 +『还有 2 个』提示",
       "sleep 1; echo task-1" in _cap["txt"] and "sleep 6; echo task-6" in _cap["txt"]
       and "sleep 7; echo task-7" not in _cap["txt"]
       and "还有 2 个" in _cap["txt"] and _cap["txt"].count("×") == 6
       and _cap["rows"] == 7,
       (_cap["h"], _cap["rows"], _cap["txt"]))
    ck("停止中的任务显示『停止中』状态", "停止中" in _cap["txt"], _cap["txt"])
    ck("宽屏 120 列后台框仍限宽 ≤96(不铺满窗口)",
       _cap["w"] <= 96 and _cap["right"] <= _cap["screen_w"], (_cap["w"], _cap["right"]))
    ck("再点头行可收起:回到 1 行、框隐藏、箭头朝右",
       _cap["h_collapsed_again"] == 1 and _cap["body_disp_again"] == "none"
       and "▸ 8 个 Shell" in _cap["head_again"],
       (_cap["h_collapsed_again"], _cap["body_disp_again"], _cap["head_again"]))
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("TUI #bgbar 限高限宽检查无异常", False, repr(_e))

print("=== 6. run_tui 退出 finally 收掉全部后台进程(A1) ===")
bgproc.reset_for_tests()
_ident6, p6, _l6 = spawn("trap '' TERM; sleep 46")
time.sleep(0.2)
_orig_ma = tui.make_app


class _FakeApp:
    def run(self, mouse=True):
        return 0


try:
    tui.make_app = lambda *a, **kw: _FakeApp()
    tui.run_tui(lambda *a: None)
finally:
    tui.make_app = _orig_ma
ck("run_tui 退出后忽略 TERM 的后台进程也被收掉",
   wait_gone([p6.pid], 2.0) and bgproc.snapshot() == [],
   (pid_alive(p6.pid), bgproc.snapshot()))

print("=== 7. SIGTERM 清理处理器也收后台进程 ===")
bgproc.reset_for_tests()
_sig_code = (
    "import os,sys,time\n"
    "sys.path.insert(0, %r)\n"
    "os.environ['WCHAT_NO_SETUP']='1'\n"
    "from wchat_py import bgproc, termpty\n"
    "import subprocess\n"
    "p=subprocess.Popen(['bash','-c','sleep 47'],stdin=subprocess.DEVNULL,"
    "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)\n"
    "bgproc.register(p,'sleep 47','')\n"
    "termpty.install_signal_cleanup()\n"
    "print(p.pid, flush=True)\n"
    "time.sleep(60)\n"
) % REPO
_proc = subprocess.Popen([sys.executable, "-c", _sig_code], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
try:
    line = _proc.stdout.readline().strip()
    spid = int(line) if line.isdigit() else 0
    time.sleep(0.3)
    alive_before = bool(spid) and pid_alive(spid)
    _proc.send_signal(signal.SIGTERM)
    _proc.wait(timeout=10)
    gone = wait_gone([spid], 2.0) if spid else False
finally:
    if _proc.poll() is None:
        _proc.kill(); _proc.wait()
ck("信号清理前子进程活着", alive_before, spid)
ck("wchat 收到 SIGTERM 后后台进程也被收掉", gone, spid)

print("=== 8. 模型侧感知:background_processes 工具 + 变化附注注入 ===")
bgproc.reset_for_tests()
from wchat_py import toolrun as TR2  # noqa: E402
_no = TR2._run_tool("background_processes", "{}")
ck("无后台进程时工具明说没有", "没有后台进程" in (_no or ""), repr(_no)[:160])
_id8, p8, _l8 = spawn("sleep 48", label="node server.js --port 8080")
_tool8 = TR2._run_tool("background_processes", "{}")
ck("工具列出 PID/命令/状态/日志",
   all(x in (_tool8 or "") for x in ("PID=%d" % p8.pid, "node server.js --port 8080",
                                      "运行中", "日志")), repr(_tool8)[:200])
ck("工具说明只读/由用户点 × 停止", "只读" in (_tool8 or "") and "×" in (_tool8 or ""),
   repr(_tool8)[-120:])
with open(os.path.join(REPO, "wchat_py", "tools_spec.json"), encoding="utf-8") as _f:
    _tspec = json.load(_f)
_bg_desc = [x["function"]["description"] for x in _tspec
            if x.get("function", {}).get("name") == "background_processes"][0]
_sh_desc = [x["function"]["description"] for x in _tspec
            if x.get("function", {}).get("name") == "run_shell_command"][0]
ck("background_processes 描述告知自动通知且不要 sleep/tail -f/轮询",
   "自动发起一轮完成通知" in _bg_desc and "不要用 sleep / tail -f" in _bg_desc
   and "轮询等待" in _bg_desc, _bg_desc[-260:])
ck("run_shell_command 描述同样禁止 sleep/tail -f/循环轮询等待",
   "自动发起一轮完成通知" in _sh_desc and "不要用 sleep / tail -f" in _sh_desc
   and "轮询等待" in _sh_desc, _sh_desc[-300:])
# 用户停止 → with_events_note 把变化挂到最后一条消息尾部,不改原消息/不落历史
bgproc.request_stop(_id8)
for _ in range(60):
    bgproc.poll()
    if not bgproc.snapshot():
        break
    time.sleep(0.04)
_orig_msgs = [{"role": "user", "content": "继续"}]
_got_msgs = bgproc.with_events_note(_orig_msgs)
ck("变化附注只改请求副本(不修改原 messages)",
   _orig_msgs[0]["content"] == "继续" and _got_msgs is not _orig_msgs
   and isinstance(_got_msgs[-1], dict), (_orig_msgs, _got_msgs))
_tail = _got_msgs[-1].get("content") or ""
ck("附注直接点名被停进程:状态变化 + id/PID/命令 + 无需再调工具",
   "后台进程状态变化" in _tail and "用户已手动停止后台进程" in _tail
   and ("id=%s" % _id8) in _tail and ("PID=%d" % p8.pid) in _tail
   and "node server.js" in _tail and "无需再调用工具确认" in _tail,
   repr(_tail)[:320])
ck("无新变化时不再重复注入(原样返回)",
   bgproc.with_events_note(_orig_msgs) is _orig_msgs)
# 退出事件(非零退出码)
_id9, p9, _l9 = spawn("exit 3", label="crasher")
for _ in range(60):
    bgproc.drain_events() if False else bgproc.poll()
    if not bgproc.snapshot():
        break
    time.sleep(0.04)
_ev9 = bgproc.drain_events()
ck("非零退出事件含真实退出码", len(_ev9) == 1 and _ev9[0]["kind"] == "exited"
   and _ev9[0]["rc"] == 3, _ev9)
# list 型 content 的请求也能挂载
_id10, p10, _l10 = spawn("sleep 49", label="list-content-svc")
bgproc.request_stop(_id10)
for _ in range(60):
    bgproc.poll()
    if not bgproc.snapshot():
        break
    time.sleep(0.04)
_lm = [{"role": "user", "content": [{"type": "text", "text": "看图"}]}]
_lr = bgproc.with_events_note(_lm)
ck("list 型 content 以 text 部件追加附注",
   isinstance(_lr[-1].get("content"), list)
   and _lr[-1]["content"][-1].get("type") == "text"
   and "后台进程状态变化" in _lr[-1]["content"][-1].get("text", ""),
   repr(_lr)[:240])

print("=== 9. 退出事件增强 + 按类型 drain + 完成通知 prompt ===")
bgproc.reset_for_tests()
_id11, p11, _l11 = spawn("echo BG-NOTIFY-OUT; exit 7", label="notify-task")
for _ in range(100):
    bgproc.poll()
    if not bgproc.snapshot():
        break
    time.sleep(0.03)
_ev11 = bgproc.drain_events(kinds=("exited",))
ck("自然退出事件含 rc/log/duration 字段",
   len(_ev11) == 1 and _ev11[0].get("kind") == "exited"
   and _ev11[0].get("rc") == 7 and _ev11[0].get("log") == _l11
   and float(_ev11[0].get("duration") or 0) >= 0.0, repr(_ev11))
_notify11 = bgproc.format_completion_prompt(_ev11)
ck("自动通知 prompt: 标明系统生成/退出码/日志路径/read_file/background_processes",
   all(x in _notify11 for x in (
       "后台任务完成通知", "系统自动生成", "不是用户的新指令",
       "退出码=7", "日志=%s" % _l11, "read_file", "不要编造未读取的日志内容",
       "background_processes")), repr(_notify11[:500]))
# 按类型取 exited 时不能把 user_stopped 顺手吞掉
_id12, p12, _l12 = spawn("sleep 53", label="keep-user-stop")
time.sleep(0.1)
bgproc.request_stop(_id12)
for _ in range(100):
    bgproc.poll()
    if not bgproc.snapshot():
        break
    time.sleep(0.03)
_id13, p13, _l13 = spawn("exit 0", label="keep-natural")
for _ in range(100):
    bgproc.poll()
    if not bgproc.snapshot():
        break
    time.sleep(0.03)
_ex13 = bgproc.drain_events(kinds=("exited",))
_left13 = bgproc.drain_events()
ck("drain_events(kinds=exited) 只取自然退出,user_stopped 留在队列",
   len(_ex13) == 1 and _ex13[0].get("id") == _id13
   and len(_left13) == 1 and _left13[0].get("kind") == "user_stopped"
   and _left13[0].get("id") == _id12,
   repr((_ex13, _left13)))

print("=== 10. TUI 空闲自动通知:自然退出触发/忙时不并发/手动停止不触发/开关与链上限 ===")


async def _bg_notify_ui_check():
    import contextlib
    import io
    _saved_env = {k: os.environ.get(k) for k in
                  ("WCHAT_BG_NOTIFY", "WCHAT_BG_NOTIFY_MAX")}
    try:
        os.environ.pop("WCHAT_BG_NOTIFY", None)
        os.environ.pop("WCHAT_BG_NOTIFY_MAX", None)
        bgproc.reset_for_tests()
        calls = []
        auto_spawn = {"on": False}

        def _hl(text, emit, stream, reason, poll_pending=None):
            calls.append(text)
            stream("AUTO-REPLY")
            if auto_spawn["on"] and "后台任务完成通知" in text:
                spawn("exit 0", label="chain-next")

        def _ui_text(app):
            from rich.text import Text
            out = []
            for c in app.query_one("#content", VerticalScroll).children:
                r = getattr(c, "content", "")
                if isinstance(r, Text):
                    out.append(r.plain)
                elif hasattr(r, "markup"):
                    out.append(r.markup)
                else:
                    out.append(str(r))
            return "\n".join(out)

        async def _wait(pilot, pred, timeout=5.0):
            end = time.time() + timeout
            while time.time() < end:
                await pilot.pause()
                await asyncio.sleep(0.03)
                if pred():
                    return True
            return pred()

        app = tui.make_app(_hl)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()

            # A. 空闲自然退出 → 自动发起一轮
            _iA, _pA, _lA = spawn("echo AUTO-NOTIFY; exit 0", label="auto-idle")
            await _wait(pilot, lambda: len(calls) >= 1 and not app._busy)
            _txtA = _ui_text(app)
            ck("10A 自然退出:空闲 TUI 自动发起一轮模型对话", len(calls) == 1, repr(calls))
            ck("10A prompt 含完成通知/退出码/日志路径/read_file 指导",
               all(x in calls[0] for x in ("后台任务完成通知", "退出码=0",
                                           "日志=%s" % _lA, "read_file")), repr(calls[:1])[:500])
            ck("10A UI 显示灰色自动通知提示,不伪装成用户输入回显",
               "后台任务已结束，自动通知模型继续" in _txtA
               and "❯ 【后台任务完成通知" not in _txtA, repr(_txtA[-400:]))
            ck("10A 模型回复正常上屏", "AUTO-REPLY" in _txtA, repr(_txtA[-200:]))

            # B. 模型忙时不并发发起;空闲后补发
            calls.clear()
            app._busy = True
            _iB, _pB, _lB = spawn("exit 0", label="while-busy")
            await _wait(pilot, lambda: not bgproc.snapshot(), 3.0)
            for _ in range(8):
                await pilot.pause(); await asyncio.sleep(0.05)
                app._bg_refresh(force=True)
            ck("10B _busy=True 时后台退出不并发发起新对话", len(calls) == 0, repr(calls))
            app._busy = False
            app._bg_refresh(force=True)
            await _wait(pilot, lambda: len(calls) >= 1 and not app._busy)
            ck("10B 空闲后补发完成通知", len(calls) == 1 and "后台任务完成通知" in calls[0],
               repr(calls[:1])[:400])

            # C. 用户手动点 × 停止:不主动开口,事件保留给下次请求
            calls.clear()
            _iC, _pC, _lC = spawn("sleep 54", label="manual-stop")
            await _wait(pilot, lambda: any(x["id"] == _iC for x in bgproc.snapshot()), 2.0)
            bgproc.request_stop(_iC)
            await _wait(pilot, lambda: not bgproc.snapshot(), 3.0)
            for _ in range(8):
                await pilot.pause(); await asyncio.sleep(0.06)
                app._bg_refresh(force=True)
            ck("10C 用户手动停止不自动发起对话", len(calls) == 0, repr(calls))
            _msgsC = [{"role": "user", "content": "继续"}]
            _gotC = bgproc.with_events_note(_msgsC)
            ck("10C user_stopped 事件仍保留给下次请求",
               "用户已手动停止后台进程" in str(_gotC[-1].get("content") or ""),
               repr(_gotC[-1].get("content"))[:240])

            # D. WCHAT_BG_NOTIFY=0 关闭自动通知,事件不丢
            calls.clear()
            os.environ["WCHAT_BG_NOTIFY"] = "0"
            _iD, _pD, _lD = spawn("exit 0", label="disabled-notify")
            await _wait(pilot, lambda: not bgproc.snapshot(), 3.0)
            for _ in range(8):
                await pilot.pause(); await asyncio.sleep(0.05)
                app._bg_refresh(force=True)
            ck("10D WCHAT_BG_NOTIFY=0 时不自动发起", len(calls) == 0, repr(calls))
            _evD = bgproc.drain_events(kinds=("exited",))
            ck("10D 关闭自动通知时退出事件仍保留给下次请求",
               len(_evD) == 1 and _evD[0].get("id") == _iD, repr(_evD))
            os.environ.pop("WCHAT_BG_NOTIFY", None)

            # E. 连续自动续轮上限:每次通知又起一个后台任务,最多续 N 次
            # 先发一条用户消息把连续计数清零(前面 A/B 已经用掉两次自动续轮)
            calls.clear()
            app._handle_line_text("reset-before-chain")
            await _wait(pilot, lambda: calls == ["reset-before-chain"] and not app._busy, 3.0)
            calls.clear()
            os.environ["WCHAT_BG_NOTIFY_MAX"] = "1"
            auto_spawn["on"] = True
            _iE, _pE, _lE = spawn("exit 0", label="chain-1")
            await _wait(pilot, lambda: len(calls) >= 1 and not app._busy, 4.0)
            # 等它派生的第二个任务退出
            for _ in range(60):
                await pilot.pause(); await asyncio.sleep(0.05)
                app._bg_refresh(force=True)
                if not bgproc.snapshot():
                    break
            # 多等几个 tick,确认达到上限后没有第二次自动通知
            for _ in range(8):
                await pilot.pause(); await asyncio.sleep(0.05)
                app._bg_refresh(force=True)
            ck("10E WCHAT_BG_NOTIFY_MAX=1:链式任务只自动续 1 轮",
               len(calls) == 1, repr(calls[:3]))
            _evE = bgproc.drain_events(kinds=("exited",))
            ck("10E 超过上限的退出事件保留给下次请求(不丢)",
               len(_evE) >= 1, repr(_evE))
            os.environ.pop("WCHAT_BG_NOTIFY_MAX", None)
            auto_spawn["on"] = False

            # F. 用户真实输入重置连续次数(再触发一次自动通知)
            calls.clear()
            app._handle_line_text("user-turn")
            await _wait(pilot, lambda: calls == ["user-turn"] and not app._busy, 3.0)
            ck("10F 用户输入正常走原路径并重置续轮计数", calls == ["user-turn"], repr(calls))
            calls.clear()
            _iF, _pF, _lF = spawn("exit 0", label="after-user-reset")
            await _wait(pilot, lambda: len(calls) >= 1 and not app._busy, 4.0)
            ck("10F 用户输入后后台完成仍能自动通知", len(calls) == 1
               and "后台任务完成通知" in calls[0], repr(calls[:1])[:400])
    finally:
        for k, v in _saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


try:
    asyncio.run(_bg_notify_ui_check())
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("TUI 空闲自动通知检查无异常", False, repr(_e))

print("=== 11. auto 签字面板标明后台完成自动通知规则 ===")
try:
    import contextlib
    import io as _io
    import shutil as _sh11
    from wchat_py import auto_enable as _ae
    _ad = tempfile.mkdtemp(prefix="bg_auto_panel_")
    _keys11 = ("CT_HOME", "WCHAT_AUTO_ASSUME_YES", "WCHAT_BG_NOTIFY",
               "WCHAT_BG_NOTIFY_MAX", "AUTO_AUDIT_LOG", "WCHAT_AUTO_BACKUP_DIR",
               "WCHAT_AUTO_BACKUPS", "WCHAT_AUTO_APPROVALS",
               "WCHAT_AUTO_MARKER_ALREADY", "AUTO_MODE", "WCHAT_AUTO_MODE")
    _sv11 = {k: os.environ.get(k) for k in _keys11}
    try:
        os.environ["CT_HOME"] = _ad
        os.environ["WCHAT_AUTO_ASSUME_YES"] = "1"
        os.environ["WCHAT_BG_NOTIFY_MAX"] = "7"
        os.environ.pop("WCHAT_BG_NOTIFY", None)
        _buf = _io.StringIO()
        with contextlib.redirect_stdout(_buf):
            _okp = _ae.enable("sandbox")
        _op = _buf.getvalue()
        ck("11 auto 面板告知后台完成自动通知与上限/关闭开关",
           bool(_okp) and "后台通知" in _op and "最多连续 7 次" in _op
           and "WCHAT_BG_NOTIFY=0" in _op, _op[-600:])
    finally:
        for k, v in _sv11.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        _sh11.rmtree(_ad, ignore_errors=True)
except Exception as _e:
    import traceback
    traceback.print_exc()
    ck("auto 面板后台通知检查无异常", False, repr(_e))

cleanup_all()
print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
sys.exit(0 if F == 0 else 1)
