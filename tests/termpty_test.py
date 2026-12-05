#!/usr/bin/env python3
"""termpty.pty_run 自检：pty 输出捕获、超时进程组杀、rc 透传。末行 RESULT ...。"""
import os
import signal
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from wchat_py.termpty import pty_run  # noqa: E402

p = f = 0


def ck(name, ok, detail=""):
    global p, f
    if ok:
        p += 1
        print("  ok   %s" % name)
    else:
        f += 1
        print("  FAIL %s%s" % (name, (": " + detail) if detail else ""))


disp, full, rc, to, intr = pty_run(["/usr/bin/printf", "a\nb\nc\n"], timeout=10)
ck("printf rc=0", rc == 0, "rc=%r" % rc)
ck("printf 未超时", to is False)
ck("三行都在", all(x in full for x in ("a\n", "b\n", "c\n")), repr(full))
ck("display 非空", len(disp) >= 1, repr(disp))

t0 = time.monotonic()
disp, full, rc, to, intr = pty_run(["/bin/sleep", "5"], timeout=1.0)
dt = time.monotonic() - t0
ck("sleep 超时命中", to is True, "to=%r" % to)
ck("超时后及时返回(<3s)", dt < 3.0, "%.2fs" % dt)

disp, full, rc, to, intr = pty_run(["/bin/sh", "-c", "exit 7"], timeout=10)
ck("exit 7 透传 rc=7", rc == 7, "rc=%r" % rc)

# ---- should_cancel:worker 线程里的前台命令必须能被取消 ----------------------
# 真因(2026-12 用户实报"连按 Ctrl+C 都停不下来,倒计时还剩 191 秒"):
# TUI 把一轮 turn 放 worker 线程,而 `signal.signal` 在 worker 里装不了(抛 ValueError)
# ⇒ handle_sigint 静默降级为"不接管 SIGINT";又,Textual 的 Ctrl+C 是按键、**根本不产生
# SIGINT**。两头都不通,前台命令只能干等到超时。所以取消必须有第二条**轮询标志**的路。
from wchat_py import cancel as _cxl


def _in_worker(cancelable, cmd, timeout, mark):
    """在 worker 线程里跑 pty_run(复刻 TUI 的执行环境)。"""
    box = {}

    def _w():
        try:
            box["r"] = pty_run(["bash", "-c", cmd], timeout=timeout, win=5,
                               should_cancel=_cxl.cancelled if cancelable else None)
        except Exception as e:                       # pragma: no cover
            box["e"] = e

    th = threading.Thread(target=_w, daemon=True)
    th.start()
    return th, box


def _reap():
    """清掉本用例起的唯一时长 sleep(337s,正常不会撞上别的进程)。"""
    subprocess.run(["pkill", "-f", "sleep 337"], capture_output=True)


_cxl.clear()
# 用一个不常见的时长当标记:ps/pkill 按 "sleep 337" 精确匹配,不会误伤。
# 判"命令还在跑"用 **worker 线程是否存活**,比 ps 更准(pty_run 返回即线程结束)。
_CMD, _TO = "sleep 337", 300

# 对照组:不传 should_cancel = 修复前的行为。**必须能复现"杀不掉"**,否则说明这条
# 用例根本没在测真问题(若哪天代码变成"信号也能管",这里会红,那是要重新审视的)。
th, box = _in_worker(False, _CMD, _TO, "x")
time.sleep(1.0)
_cxl.request()
th.join(timeout=4)
still_running = th.is_alive()          # True = 置了标志也没停下(旧 bug)
_reap()
_cxl.clear()
ck("对照组(无 should_cancel)确实杀不掉(复现旧 bug)", still_running is True,
   "thread_alive=%r" % still_running)

# 修复后:传 should_cancel → 置标志必须立刻停下,并如实报 intr
th, box = _in_worker(True, _CMD, _TO, "x")
time.sleep(1.0)
t0 = time.monotonic()
_cxl.request()
th.join(timeout=8)
dt2 = time.monotonic() - t0
stopped = not th.is_alive()
_reap()
_cxl.clear()
ck("修复后:置标志后命令被杀掉(线程返回)", stopped is True, "thread_alive=%r" % th.is_alive())
ck("修复后:1 秒内停下(用户按了就不该再等)", dt2 < 1.0, "%.2fs" % dt2)
_r = box.get("r")
ck("修复后:intr 非 0(上层据此显示「已中断」)", _r and _r[4] > 0, repr(_r[4] if _r else None))
ck("修复后:不算超时(是用户中断,不是到时)", _r and _r[3] is False, repr(_r[3] if _r else None))

# 不传 should_cancel 时行为不能变(非 TUI 路径零影响)
disp, full, rc, to, intr2 = pty_run(["/usr/bin/printf", "z\n"], timeout=10)
ck("不传 should_cancel 时照常工作", rc == 0 and "z" in full and intr2 == 0,
   "rc=%r intr=%r" % (rc, intr2))

print("RESULT total=%d pass=%d fail=%d" % (p + f, p, f))
sys.exit(0 if f == 0 else 1)