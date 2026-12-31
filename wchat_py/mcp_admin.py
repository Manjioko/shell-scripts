"""mcp_admin —— MCP 的**运行态唯一**管理入口(状态/诊断/重试/重启)。

清单的安装/移除由另设的始终注册工具 `mcp_manage` 负责(预览+人工确认+台账/审计)。

## 为什么必须有它

实测事故(2026-12):用户问"wechatide mcp 拉不起来"。模型手里只有
`mcp_tools`/`mcp_schema`/`mcp_call` 三个**只读/只调用**的工具,没有任何"看状态/启停"的
入口,于是它自己 `run_shell_command` 跑 `npx mcporter list`、自己 `cat` 两份 JSON、
自己判断"哪份是对的" —— 结论是**错的**(它读的是 `~/.mcporter` 那份过期副本,
然后编了个"启动失败被过滤"的原因,而那个 server 一直是健康的)。

根因不是模型笨,是**我们没给它做这件事的正规入口**,却把 shell 那条野路留着。

## 三条设计约束(每条都对应一次实测)

1. **只读优先,写操作加归属门**。daemon 是**全机共享**的(见项目记忆「座位是假保护」),
   无脑重启会打断 Claude Desktop 等别家程序。所以 `restart_daemon` 必须复用
   `_remember_daemon_owner` 的归属判据:本会话拉起的 + 没有别的 wchat 在用。

2. **不许改配置**。改清单是 `wchat mcp add/remove`(人跑的命令)。
   让模型改安全边界 = 自己给自己发权限,与 `-auto` 的"白名单启动时一次批好"同一条纪律。

3. **MCP 不可用时也要能用**。`mcp_admin` 的 doctor/status 恰恰是"MCP 坏了"时最需要的,
   所以它**不能**走 `_dispatch` 开头那个 `ensure_ready()` 失败即返回 —— 那会让
   "诊断工具在出事时正好不可用"。
"""

from __future__ import annotations

import json
import os
import sys


def _mb():
    from wchat_py import mcp_bridge as mb
    return mb


def _active_blocked():
    """这次“探测/重试/重启”是否被策略挡住(只读 status/doctor 不受影响)。"""
    from wchat_py import mcp_boot as boot
    if os.environ.get("MCP_DISABLE") == "1" or boot._ST[0] == "denied":
        return "MCP 已由用户关闭(-no-mcp / -mcp=off),本会话不探测、不重试、不重启 daemon。"
    if (os.environ.get("AUTO_MODE") or os.environ.get("WCHAT_AUTO_MODE") or "").strip():
        if os.environ.get("MCP_ENABLE") != "1":
            return "auto 模式下不启用 MCP(无人值守),不做探测/重试/重启。"
    return ""


def _status_text(probe=False):
    """当前状态。**默认不探测**（毫秒级返回）；`probe=True` 才去真连一遍（数秒）。

    为什么要区分(实测):我在实现时直接调了 `mb.list_json()` 取健康信息,
    结果一次 `status` 花了 **35 秒**(daemon 冷启动 + 探测 5 个 server)。
    诊断工具的第一要求是"随手就能查",让它一调就等半分钟等于没人会用 ——
    模型也会因此放弃查、转头去扒 shell(正是本工具要消灭的行为)。

    所以:
      · 默认:只读文件 + 环境变量(0 次子进程调用)。告诉你**配置是什么、开没开、
        daemon 有没有在跑**——这些足以判断 90% 的问题;
      · `probe=True`:才真去连一遍拿健康(几秒),显式要求才付这个代价。
    """
    mb = _mb()
    from wchat_py import mcp_boot as boot

    p = mb.config_path()
    declared = mb.config_servers()
    out = ["**清单(唯一生效)**: %s" % p]
    # 明确说清"开没开" —— 用户实测后的困惑:"模型没调 mcp_admin 开启 MCP,为什么直接能用?"
    # 因为**它在真终端交互模式下默认就开**(惰性:只注册工具,首次调用才探测),
    # 不需要任何显式"开启"动作。这里必须写明,否则会让人以为要么漏了一步、
    # 要么 mcp_admin 的"启停"是摆设。
    st_env = os.environ.get("MCP_STATE") or ""
    en_env = os.environ.get("MCP_ENABLE") or ""
    if st_env == "failed" or boot._ST[0] == "failed":
        out.append("**状态**: 本会话探测失败 —— 跑 action=doctor 看根因")
    elif st_env in ("off", "denied") or (en_env == "0" and not os.environ.get("MCP_REQUESTED")):
        out.append("**状态**: 本会话 MCP 已关闭(-mcp=off / -no-mcp / auto 档不予启用)")
    elif st_env in ("ready", "busy", "ok", "degraded"):
        out.append("**状态**: 本会话已连接(惰性模式:用到时才探测)")
    elif en_env == "0":
        out.append("**状态**: 本会话 MCP 已关闭(-mcp=off / -no-mcp / auto 档不予启用)")
    else:
        out.append("**状态**: 惰性待用(工具已登记,首次调用才探测;"
                   "真终端交互下默认开,不需要额外『开启』)")
    if not os.path.isfile(p):
        out.append("  ⚠ 这个文件不存在 —— MCP 没有可用配置。让用户跑 `wchat mcp` 或重开 wchat。")
        return "\n".join(out)
    out.append("  声明的 server(%d): %s" % (len(declared), ", ".join(declared) or "(无)"))

    # 健康信息:优先用**本会话已探测的缓存**(不额外花时间);
    # 没缓存且调用方没要求 probe → 明说"还没探测",并给出下一步。
    snap = None
    if probe:
        _before = mb.sock_state()
        snap, err = mb.list_json(timeout=None)
        if not err:
            try:
                if boot._adopt_daemon_after_probe(_before):
                    import atexit
                    atexit.register(boot._atexit_stop)
            except Exception:
                pass
        if err:
            out.append("  ⚠ 探测失败: %s" % err)
            snap = None
    else:
        try:
            snap = boot._SNAP[0]
        except Exception:
            snap = None
        if not snap:
            out.append("  · 健康未测(本会话还没连过)。要现在连一遍:"
                       "action=status 加 probe,或直接 action=retry(会花几秒)")
    if snap:
        for s in snap:
            n = s.get("name") or "?"
            st = s.get("status") or "?"
            tools = len(s.get("tools") or [])
            if st == "ok" and tools:
                out.append("  ✓ %-18s %d 个工具" % (n, tools))
            else:
                issue = (s.get("issue") or {}).get("rawMessage") or s.get("error") or ""
                out.append("  ✗ %-18s status=%s %s" % (n, st, str(issue)[:80]))
        cnt = mb.LAST_COUNTS or {}
        out.append("  上游 counts: %s" % (" ".join("%s=%s" % kv for kv in cnt.items()) or "无"))

    # daemon 侧:**只读文件,不跑 npx**（daemon_pid() 要 4 秒）。
    pid, _ts = boot._read_daemon_owner()
    sock = mb.sock_path()
    out.append("**daemon**: %s"
               % (("标记 pid %d" % pid) if pid else "无归属标记"))
    try:
        _sock_ok = os.path.exists(sock)
    except Exception:
        _sock_ok = False
    out.append("  socket: %s" % ("存在(%s)" % sock if _sock_ok else "**不存在**(daemon 未跑)"))
    return "\n".join(out)


def _doctor_text():
    """诊断"server 不见了/连不上"这类问题的**根因**。全部只读。"""
    mb = _mb()
    from wchat_py import mcp_boot as boot

    out = ["## MCP 体检"]
    p = mb.config_path()
    home = os.environ.get("HOME") or ""
    legacy = os.path.join(home, ".mcporter", "mcporter.json")
    # 提前说明"这次会慢" —— 它要跑 npx 问 daemon 连接数(约 4 秒)。
    # 不说明的话,模型会以为工具卡住、转头去扒 shell(正是本工具要消灭的行为)。
    out.append("(深度诊断,需几秒:会向 daemon 查询连接数)")

    # ① 清单唯一性 —— 这是上次误诊的根因
    out.append("1) **生效清单是否唯一**")
    out.append("   唯一生效: %s" % p)
    if os.path.exists(legacy):
        same = False
        try:
            with open(legacy, "rb") as a, open(p, "rb") as b:
                same = a.read() == b.read()
        except Exception:
            pass
        if same:
            out.append("   ✓ %s 与它内容相同(无风险)" % legacy)
        else:
            out.append("   ⚠ **%s 还存在,且内容不同** —— 这就是「两份清单」的来源。" % legacy)
            out.append("     它是旧副本,mcporter 自己(裸跑)会读它,但 wchat 不读。"
                       "被它误导会得出错误结论。wchat 启动时只复制迁移、不会替用户删除它;"
                       "确认没用后请用户自行移走。")
    else:
        out.append("   ✓ %s 不存在(不会误导)" % legacy)

    # ② imports 收口 —— 没收口会把别家程序的 server 混进来
    out.append("2) **imports 是否收口**(不收口会混进别的 AI 工具的 server)")
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            cfg = json.load(f)
        imp = cfg.get("imports")
        if imp == []:
            out.append("   ✓ imports 是空数组(只用自己的清单)")
        elif imp is None:
            out.append("   ⚠ **imports 字段缺失** —— mcporter 会默认扫 cursor/claude-code/"
                       "claude-desktop/codex/windsurf/opencode/vscode 七家的配置,"
                       "把它们的 server 也带进来(能力面被外部文件控制)。"
                       "修:让用户在该文件里加 \"imports\": []")
        else:
            out.append("   ⚠ imports = %s —— 会额外导入这些来源" % json.dumps(imp, ensure_ascii=False))
    except Exception as e:
        out.append("   ⚠ 读不了清单: %s" % e)

    # ③ daemon 连接数 vs 声明数
    out.append("3) **daemon 连接数是否超配**")
    declared = mb.config_servers()
    st = boot.daemon_status_json()
    if not st:
        out.append("   · daemon 未运行(首次调用 MCP 时会自动拉起)")
    else:
        conns = st.get("connections") or st.get("views") or []
        n = len(conns) if isinstance(conns, list) else st.get("connected") or 0
        try:
            n = int(n)
        except (TypeError, ValueError):
            n = 0
        if n > max(1, len(declared)) * 2:
            out.append("   ⚠ daemon 里有 %d 条连接,而只声明了 %d 个 server —— 有堆积。" % (n, len(declared)))
            out.append("     可试 action=restart_daemon(会先检查归属,不是本会话的会拒绝)")
        else:
            out.append("   ✓ %d 条连接 / %d 个声明(正常)" % (n, len(declared)))

    # ④ 我们这边的状态机
    out.append("4) **本会话状态机**")
    out.append("   MCP_STATE=%s MCP_ENABLE=%s"
               % (os.environ.get("MCP_STATE") or "?", os.environ.get("MCP_ENABLE") or "?"))
    return "\n".join(out)


def _retry_text():
    """本会话重新探测一次(成功后恢复 schema / known / 执行层)。"""
    from wchat_py import mcp_boot as boot

    _blk = _active_blocked()
    if _blk:
        return "⚠ 不能重试: %s" % _blk
    try:
        boot._ensure_manifest_and_migrate()
    except Exception:
        pass
    # 清掉终态,允许重探
    try:
        boot._ST[0] = "idle"
        boot._BOOT_SRV[0] = None
        boot._SNAP[0] = None
        boot._ERR[0] = ""
        boot._ERR_RAW[0] = ""
        boot._PROBES[0] = 0
    except Exception:
        pass
    os.environ["MCP_STATE"] = "idle"
    ok, why = boot.ensure_ready()
    if ok:
        boot._mark_ready()
        names = [s.get("name") for s in (boot._BOOT_SRV[0] or [])]
        return "✅ 重新探测成功,当前可用 server(%d): %s" % (len(names), ", ".join(names))
    return "⚠ 重新探测仍失败: %s" % (why or "原因不详")


def _restart_text():
    """重启 daemon。**先过归属门** —— daemon 全机共享,不能贸然重启。"""
    mb = _mb()
    from wchat_py import mcp_boot as boot

    pid = boot.daemon_pid()
    opid, _ts = boot._read_daemon_owner()
    if opid and not pid:
        return ("拒绝重启:**拿不到当前 daemon pid**,无法确认它是否本会话拉起的"
                "(归属标记 pid=%s)。daemon 全机共享,不能冒险停掉别家的进程。\n"
                "请先 `mcp_admin action=status probe=true` 或让用户执行 "
                "`wchat mcp status` 确认现状。" % opid)
    if not pid:
        return ("拒绝重启:**拿不到当前 daemon pid**,也无归属标记,无法确认有没有"
                " daemon 在跑,更不能贸然停掉全机共享的 daemon。\n"
                "请先 `mcp_admin action=status probe=true` 或让用户执行 "
                "`wchat mcp status` 确认现状。")
    if not opid and pid:
        return ("拒绝重启:**这个 daemon 没有归属标记**(活着 pid=%s),不是本会话拉起的。\n"
                "daemon 是全机共享的(socket 只有一个),重启会打断 Claude Desktop 等"
                "别家程序。请让用户自己在终端里确认后执行 `wchat mcp restart`,"
                "或重开会话让 wchat 重新认领。" % pid)
    if opid and opid != pid:
        return ("拒绝重启:**这个 daemon 不是本会话拉起的**(标记 pid=%s,活着 pid=%s)。\n"
                "daemon 是全机共享的(socket 只有一个),重启会打断 Claude Desktop 等"
                "别家程序。请让用户自己在终端里确认后执行 `wchat mcp restart`,"
                "或重开会话让 wchat 重新认领。"
                % (opid or "无", pid))
    owners = boot._owners_read()
    me = os.getpid()
    others = [(p, t) for (p, t) in owners if p != me and boot._alive(p)]
    if others:
        return ("拒绝重启:还有 %d 个别的 wchat 会话在用这个 daemon(pid: %s)。\n"
                "重启会把它们一起断掉。请让用户确认后自己执行 `wchat mcp restart`。"
                % (len(others), ", ".join(str(p) for p, _ in others)))
    if not mb.daemon_stop():
        return "⚠ 停止 daemon 失败(可能它已经在退出)。可以再试一次 action=status 看现状。"
    boot._forget_daemon_owner()
    # ⚠ `_retry_text()` 返回的是**一句人话字符串**,不是 (ok, why) 元组 ——
    # 之前在这里写成 `ok, why = _retry_text()` 直接抛
    # `ValueError: too many values to unpack (expected 2)`,用户实测撞到。
    _retry = _retry_text()
    return "✅ 已重启 daemon。\n" + _retry


def run(action="", args=None):
    """`mcp_admin` 的实现。返回回给模型的文本。

    **刻意不依赖 `ensure_ready()`**:MCP 坏了的时候恰恰最需要它。
    """
    a = str(action or "status").strip().lower()
    if a in ("status", "st"):
        # `probe=true` 才真去连一遍拿健康(几秒);默认只读文件,毫秒返回。
        _pr = bool((args or {}).get("probe"))
        if _pr:
            _blk = _active_blocked()
            if _blk:
                return _status_text(probe=False) + "\n⚠ %s(本次未探测)" % _blk
        return _status_text(probe=_pr)
    if a in ("doctor", "diag", "check"):
        return _doctor_text()
    if a in ("retry", "reconnect", "reload"):
        return _retry_text()
    if a in ("restart_daemon", "restart", "daemon_restart"):
        _blk = _active_blocked()
        if _blk:
            return "⚠ 不能重启 daemon: %s" % _blk
        return _restart_text()
    return ("错误:action 只能是 status / doctor / retry / restart_daemon(收到 %r)。\n"
            "看现状用 status;server 不见了/连不上先跑 doctor;真连不上再 retry。"
            % (a,))