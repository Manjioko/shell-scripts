"""bgproc —— 当前 wchat 会话内的后台进程台账。

`run_shell_command(run_in_background=true)` 以前是发后即忘:Popen 对象返回后丢掉,
TUI 不知道起过什么,进程退出没人收割,退出 wchat 也不清理。本模块集中托管这批
后台进程(仅当前会话,不落盘、不跨进程共享):

- `register(popen, command, log_path)` :toolrun 启动后台进程后登记;
- `snapshot()` :TUI 轮询用;顺带 `poll()` 收割已退出的进程(避免僵尸);
- `request_stop(id)` :用户点 × 时立即向进程组 SIGTERM 并标 stopping;
- `poll()` :对 stopping 超过宽限期的进程组补 SIGKILL;由 TUI 定时调用;
- `kill_all()` :退出 wchat 时把本会话登记的全部后台进程收掉(TERM→宽限→KILL)。

进程以 `start_new_session=True` 启动,所以 pgid == pid;杀进程用 `killpg` 覆盖
bash 拉起的一整棵子进程树。仅允许停止本台账内登记的进程,不接受任意 PID。
"""
from __future__ import annotations

import atexit
import os
import signal
import threading
import time

_LOCK = threading.RLock()
_PROCS = {}          # id -> {id,pid,pgid,popen,command,log,started,status,stopped_at,kill_sent}
_SEQ = [0]
_ATEXIT_REGISTERED = [False]
_EVENTS = []          # 待模型感知的进程变化:用户停止 / 自然退出(发送下一次主请求时注入)


def _grace():
    try:
        v = float(os.environ.get("WCHAT_BG_STOP_GRACE", "0.8") or 0.8)
    except (TypeError, ValueError):
        v = 0.8
    return max(0.0, v)


def _killpg(pgid, sig):
    """向进程组发信号;进程已退/组不存在都吞掉。绝不误杀自身进程组。"""
    try:
        pgid = int(pgid or 0)
        if pgid <= 0 or pgid == os.getpgrp():
            return False
        os.killpg(pgid, sig)
        return True
    except (OSError, TypeError, ValueError):
        return False


def _poll_one(rec):
    """返回 (是否已退出, 退出码)。顺带调用 Popen.poll 收割,避免僵尸。"""
    p = rec.get("popen")
    if p is None:
        return True, -1
    try:
        rc = p.poll()
    except Exception:
        return False, None
    return (rc is not None), rc


def _reap_locked(now=None, emit_events=True):
    """收割已退出记录;对停止中的进程到期补 SIGKILL。调用方须持锁。"""
    if now is None:
        now = time.monotonic()
    grace = _grace()
    dead = []
    for ident, rec in list(_PROCS.items()):
        done, rc = _poll_one(rec)
        if done:
            dead.append((ident, rec, rc))
            continue
        if rec.get("status") == "stopping" and not rec.get("kill_sent"):
            if now - float(rec.get("stopped_at") or now) >= grace:
                _killpg(rec.get("pgid") or rec.get("pid"), signal.SIGKILL)
                rec["kill_sent"] = True
    for ident, rec, rc in dead:
        _PROCS.pop(ident, None)
        if emit_events:
            try:
                _dur = round(max(0.0, float(now) - float(rec.get("started") or now)), 1)
            except (TypeError, ValueError):
                _dur = 0.0
            _EVENTS.append({
                "kind": ("user_stopped" if rec.get("stop_origin") == "user" else "exited"),
                "id": ident,
                "pid": rec.get("pid") or 0,
                "command": rec.get("command") or "",
                "log": rec.get("log") or "",
                "duration": _dur,
                "rc": rc,
            })


def _ensure_atexit():
    if _ATEXIT_REGISTERED[0]:
        return
    _ATEXIT_REGISTERED[0] = True

    def _exit_kill():
        try:
            kill_all()
        except Exception:
            pass

    try:
        atexit.register(_exit_kill)
    except Exception:
        pass


def register(popen, command="", log_path=""):
    """登记一个刚启动的后台进程。返回台账 id。"""
    with _LOCK:
        _reap_locked()
        _SEQ[0] += 1
        ident = "bg-%d-%d" % (int(time.time() * 1000) % 1000000, _SEQ[0])
        try:
            pid = int(popen.pid)
        except Exception:
            pid = 0
        try:
            pgid = os.getpgid(pid) if pid > 0 else 0
        except OSError:
            pgid = pid
        _PROCS[ident] = {
            "id": ident,
            "pid": pid,
            "pgid": pgid,
            "popen": popen,
            "command": str(command or ""),
            "log": str(log_path or ""),
            "started": time.monotonic(),
            "status": "running",
            "stopped_at": 0.0,
            "kill_sent": False,
            "stop_origin": "",
        }
        _ensure_atexit()
        return ident


def poll():
    """收割已退出进程,并对超时未退的 stopping 进程补 SIGKILL。返回当前存活数。"""
    with _LOCK:
        _reap_locked()
        return len(_PROCS)


def snapshot():
    """返回给 UI 的只读快照(不暴露 Popen)。"""
    poll()
    with _LOCK:
        out = []
        for rec in _PROCS.values():
            out.append({
                "id": rec["id"],
                "pid": rec["pid"],
                "pgid": rec["pgid"],
                "command": rec["command"],
                "log": rec["log"],
                "started": rec["started"],
                "status": rec["status"],
            })
        return out


def request_stop(ident):
    """用户点停止:立即对本会话登记的进程组发 SIGTERM,并标 stopping。

    非阻塞;到期未退出由 poll() 补 SIGKILL。不存在/已退返回 False。
    """
    with _LOCK:
        _reap_locked()
        rec = _PROCS.get(ident)
        if rec is None:
            return False
        if rec.get("status") != "stopping":
            rec["status"] = "stopping"
            rec["stopped_at"] = time.monotonic()
            rec["kill_sent"] = False
            rec["stop_origin"] = "user"
        _killpg(rec.get("pgid") or rec.get("pid"), signal.SIGTERM)
        return True


def kill_all(grace=None):
    """收掉本会话登记的全部后台进程(退出/清理路径)。返回仍在台账中的残留数(正常 0)。"""
    g = _grace() if grace is None else max(0.0, float(grace))
    with _LOCK:
        _reap_locked(emit_events=False)
        recs = list(_PROCS.values())
        for rec in recs:
            done, _rc = _poll_one(rec)
            if not done:
                _killpg(rec.get("pgid") or rec.get("pid"), signal.SIGTERM)
                rec["status"] = "stopping"
                rec["stopped_at"] = time.monotonic()
                rec["kill_sent"] = False
                rec["stop_origin"] = "exit"
    deadline = time.monotonic() + g
    while time.monotonic() < deadline:
        with _LOCK:
            _reap_locked(emit_events=False)
            if not _PROCS:
                return 0
        time.sleep(0.03)
    with _LOCK:
        _reap_locked(emit_events=False)
        for rec in list(_PROCS.values()):
            _killpg(rec.get("pgid") or rec.get("pid"), signal.SIGKILL)
            rec["kill_sent"] = True
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        with _LOCK:
            _reap_locked(emit_events=False)
            if not _PROCS:
                return 0
        time.sleep(0.03)
    with _LOCK:
        _reap_locked(emit_events=False)
        return len(_PROCS)


def drain_events(kinds=None):
    """取出待注入模型的变化事件(用户停止/自然退出)。

    `kinds` 为 None:取出并清空全部(原有 `with_events_note` 行为);
    `kinds` 为可迭代类型(如 ("exited",)):只取这些类型,其余事件保留在队列里,
    供下一次主请求或 `with_events_note` 消费 —— 空闲自动通知只取自然退出,
    不能把"用户手动停止"事件误吞掉。
    """
    with _LOCK:
        _reap_locked()
        if kinds is None:
            evs = list(_EVENTS)
            _EVENTS.clear()
            return evs
        want = set(kinds)
        evs = [e for e in _EVENTS if e.get("kind") in want]
        if evs:
            _EVENTS[:] = [e for e in _EVENTS if e.get("kind") not in want]
        return evs


def _short_cmd(cmd, n=200):
    s = " ".join(str(cmd or "").split())
    return s if len(s) <= n else (s[: n - 1] + "…")


def _format_event_lines(events, header="[后台进程状态变化]"):
    evs = list(events or [])
    if not evs:
        return []
    lines = [header]
    for e in evs:
        pid = int(e.get("pid") or 0)
        bid = e.get("id") or "(无 id)"
        cmd = _short_cmd(e.get("command") or "") or "(命令未知)"
        tail = ""
        try:
            if e.get("duration") is not None:
                tail += ", 耗时=%.1fs" % float(e.get("duration") or 0.0)
        except (TypeError, ValueError):
            pass
        if e.get("log"):
            tail += ", 日志=%s" % e.get("log")
        if e.get("kind") == "user_stopped":
            lines.append("- 用户已手动停止后台进程：id=%s, PID=%d, 命令=%s%s"
                         % (bid, pid, cmd, tail))
        else:
            rc = e.get("rc")
            lines.append("- 后台进程已退出：id=%s, PID=%d, 命令=%s, 退出码=%s%s"
                         % (bid, pid, cmd, "未知" if rc is None else rc, tail))
    return lines


def format_events_for_model(events):
    """把进程变化事件整理成给模型看的一段附注(只在有变化时调用)。"""
    lines = _format_event_lines(events, header="[后台进程状态变化]")
    if not lines:
        return ""
    lines.append("以上变化已生效，请直接据此更新判断，不要继续认为它们仍在运行；"
                 "无需再调用工具确认，仅当需要查看当前完整列表时才调用 background_processes。")
    return "\n".join(lines)


def format_completion_prompt(events):
    """把自然退出的后台任务事件整理成空闲自动通知轮的合成 user 内容。

    只描述状态/退出码/耗时/日志路径,不把整份日志塞进上下文;模型需要时用 read_file 读。
    """
    lines = _format_event_lines(events, header="【后台任务完成通知（系统自动生成，不是用户的新指令）】")
    if not lines:
        return ""
    lines.append("")
    lines.append("请根据上述状态向用户汇报结果；如需查看实际输出，请使用 read_file 读取上面列出的日志路径"
                 "（只读需要的部分）；不要编造未读取的日志内容。"
                 "若还有其他后台进程在运行，可调用 background_processes 查看。")
    return "\n".join(lines)


def with_events_note(msgs):
    """若本会话有后台进程变化,把它们作为附注挂到请求最后一条消息上(不落历史)。

    挂在**最后一条消息尾部**而不是 system 头部:只改请求尾部,尽量保住前缀缓存;
    也不改调用方传入的 messages / 会话存盘内容,只在本次请求里让模型看到一次。
    """
    note = format_events_for_model(drain_events())
    if not note:
        return msgs
    req = list(msgs or [])
    if not req:
        return [{"role": "user", "content": note}]
    last = req[-1]
    if not isinstance(last, dict):
        req.append({"role": "user", "content": note})
        return req
    m = dict(last)
    c = m.get("content")
    if isinstance(c, str):
        m["content"] = (c + "\n\n" + note) if c else note
    elif isinstance(c, list):
        m["content"] = list(c) + [{"type": "text", "text": "\n\n" + note}]
    elif c is None:
        m["content"] = note
    else:
        m["content"] = str(c) + "\n\n" + note
    req[-1] = m
    return req


def describe_for_model():
    """`background_processes` 只读工具的输出:当前本会话仍登记的后台进程。"""
    procs = snapshot()
    if not procs:
        return ("当前本会话没有后台进程在运行。"
                "（需要长驻服务时用 run_shell_command 并设 run_in_background=true。）")
    lines = ["当前本会话后台进程(%d 个):" % len(procs)]
    for p in procs:
        status = "停止中" if p.get("status") == "stopping" else "运行中"
        cmd = _short_cmd(p.get("command") or "") or "(空)"
        lines.append("- id=%s PID=%d 状态=%s 命令=%s 日志=%s"
                     % (p.get("id"), int(p.get("pid") or 0), status, cmd,
                        p.get("log") or "(无)"))
    lines.append("说明: 本工具只读,不能启停后台进程；停止可由用户在输入框上方后台栏点 ×,或用 run_shell_command kill <该 PID>。")
    return "\n".join(lines)


def reset_for_tests():
    """测试隔离用:先收干净,再清空台账与事件。"""
    try:
        kill_all(grace=0.1)
    except Exception:
        pass
    with _LOCK:
        _PROCS.clear()
        _EVENTS.clear()
        _SEQ[0] = 0
