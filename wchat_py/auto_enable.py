#!/usr/bin/env python3
"""auto 模式装配(对应 bash auto_enable):横幅 + 签字 + 回滚点/备份 + 审计。

只做装配与状态;真正的裁决在 run_shell_command/_auto_judge。
"""
import os
import subprocess
import sys
import time


def current_mode():
    """当前 auto 档位(空串=未开启);AUTO_MODE 与 WCHAT_AUTO_MODE 双识别。"""
    return (os.environ.get("AUTO_MODE") or os.environ.get("WCHAT_AUTO_MODE") or "").strip().lower()


def _git_rev():
    try:
        p = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                           capture_output=True, text=True, timeout=5)
        return p.stdout.strip() if p.returncode == 0 else "(非 git 仓库)"
    except Exception:
        return "(非 git 仓库)"


def _branch():
    try:
        p = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"],
                           capture_output=True, text=True, timeout=5)
        return p.stdout.strip() if p.returncode == 0 else "-"
    except Exception:
        return "-"


def _count_paths(v):
    return len([x for x in (v or "").replace(",", " ").split() if x])


def marker_text():
    tier = os.environ.get("AUTO_MODE") or os.environ.get("WCHAT_AUTO_MODE") or ""
    if not tier:
        return ""
    try:
        n = int(os.environ.get("WCHAT_AUTO_APPROVALS") or 0)
    except ValueError:
        n = 0
    ct = os.environ.get("CT_HOME") or os.path.join(os.environ.get("HOME", ""), ".ct")
    alog = os.environ.get("AUTO_AUDIT_LOG") or os.path.join(ct, "auto", "audit.log")
    return ("\033[2m⚡ auto=%s · 已自动放行 %d 次 · /noauto 关闭 · 退出 /q\033[0m"
            % (tier, n))


def enable(tier):
    if not tier:
        return True
    from wchat_py import audit
    root = os.environ.get("WORK_ROOT") or os.path.realpath(os.getcwd())
    ct = os.environ.get("CT_HOME") or os.path.join(os.environ.get("HOME", ""), ".ct")
    flash = os.environ.get("FLASH_MODEL", "") or "?"
    auth = os.environ.get("AUTH_MODEL") or os.environ.get("PRO_MODEL") or flash
    allow_w = os.environ.get("WCHAT_ALLOW_WRITE", "")
    max_rounds = os.environ.get("MAX_TOOL_ROUNDS") or "250"
    cmd_to = os.environ.get("CMD_TIMEOUT") or "120"
    cmd_to_max = os.environ.get("CMD_TIMEOUT_MAX") or "3600"
    quota = os.environ.get("AUTO_MAX_APPROVALS") or "200"
    streak = os.environ.get("AUTO_DENY_STREAK") or "3"
    install = os.environ.get("WCHAT_ALLOW_INSTALL", "")
    # MCP 三态。以前只看 MCP_ENABLE,而它在启动早期就被设成 1 再没回滚 ——
    # 于是启动失败时会先打一行"⚠ MCP 不可用"、紧接着在横幅里写"MCP: 已启用",
    # 自相矛盾且指向错误的自检结论。状态由 mcp_boot.install() 实测后写入。
    _mcp_st = os.environ.get("MCP_STATE") or ""
    if _mcp_st == "ok":
        mcp = "已启用（%s 可用）" % (os.environ.get("MCP_USABLE") or "?")
    elif _mcp_st == "degraded":
        mcp = "已启用 · 降级（%s 可用）" % (os.environ.get("MCP_USABLE") or "?")
    elif _mcp_st == "lazy":
        mcp = "按需（首次调用 mcp_* 时连接）"
    elif os.environ.get("MCP_REQUESTED") == "1":
        mcp = "启用失败（见上方告警）"
    elif os.environ.get("MCP_DISABLE") == "1":
        mcp = "已关闭（-no-mcp）"
    else:
        mcp = "未启用（-mcp 开启）"

    from wchat_py import render as _render

    def _show_path(x):
        home = os.path.expanduser("~").rstrip("/")
        if home and home != "/" and (x == home or x.startswith(home + "/")):
            return "~" + x[len(home):]
        return x

    if auth and flash and auth != flash:
        _auth_txt = "%s（执行 %s）" % (auth, flash)
    else:
        _auth_txt = "同执行模型 · %s" % (auth or flash or "?")

    _nw = _count_paths(allow_w)
    if _nw:
        _write_txt = "白名单 %d 条（--allow-write）· 覆盖前备份" % _nw
    else:
        _write_txt = "未授权（--allow-write 点名）"

    _inst = [x for x in install.split() if x]
    _ski = [x for x in (os.environ.get("WCHAT_ALLOW_SKILL_INSTALL") or "").split() if x]
    _skr = [x for x in (os.environ.get("WCHAT_ALLOW_SKILL_REMOVE") or "").split() if x]
    _inst_txt = ("全开 ⚠ 任意包可执行" if "*" in _inst
                 else ("白名单 %s · 配额 %s 次" % (", ".join(_inst),
                                              os.environ.get("AUTO_MAX_INSTALLS") or "5"))
                 if _inst else "默认拒绝（--allow-install 点名）")

    _sk_txt = ("全开 ⚠" if "*" in _ski
               else ("已授权 %s" % ", ".join(_ski)) if _ski else "逐次确认")
    _skr_txt = ("全开 ⚠" if "*" in _skr
                else ("已授权 %s" % ", ".join(_skr)) if _skr else "关闭")

    _rows = [
        ("工作目录", _show_path(root)),
        ("审批模型", _auth_txt),
        ("越界读取", "自动放行 · 记入审计"),
        ("越界写入", _write_txt),
        ("硬墙", "H1–H14 始终生效（提权/凭据/系统/越界/外发/安装）"),
        ("刹车", "工具 ≤%s 轮 · 命令 ≤%ss（上限 %ss） · 放行 %s 次 · 连拒 %s 次降级"
                 % (max_rounds, cmd_to, cmd_to_max, quota, streak)),
        ("安装", _inst_txt),
        ("技能", "安装 %s · 删除 %s" % (_sk_txt, _skr_txt)),
        ("MCP", mcp),
    ]
    _bg_off = str(os.environ.get("WCHAT_BG_NOTIFY", "1")).strip().lower() in (
        "0", "false", "no", "off")
    if _bg_off:
        _rows.append(("后台通知", "已关闭（WCHAT_BG_NOTIFY=0）"))
    else:
        _rows.append(("后台通知", "空闲时自动续一轮（最多连续 %s 次；WCHAT_BG_NOTIFY=0 关闭）"
                                   % (os.environ.get("WCHAT_BG_NOTIFY_MAX") or "3")))
    _rows.append(("回滚点", "git %s @ %s" % (_branch(), _git_rev())))
    w = sys.stdout.write
    w("\n" + _render.info_panel("⚡ auto 模式 · %s" % tier, _rows,
                                 color=_render.RED))
    sys.stdout.flush()

    if os.environ.get("WCHAT_AUTO_ASSUME_YES") != "1":
        # 与其它确认块同一个形状:`└─` + 红标题 + 灰提问。
        # 这一问的答案不是 yes 而是大写 AUTO —— 那是**故意**的:开启 auto 之后
        # 敏感权限不再逐次询问,用它确保人是清醒地、主动地打下去的。
        from wchat_py.render import GREY, RED, STATUS_PREFIX, ZERO
        w("\n%s%s%s开启 auto · 敏感权限将自动放行%s\n"
          % (GREY, STATUS_PREFIX, RED, ZERO))
        w("%s     请输入大写 AUTO 确认（其他任意输入关闭）: %s" % (GREY, ZERO))
        sys.stdout.flush()
        try:
            from wchat_py.render import read_line as _read_line
            # TUI 下 stdin 归 Textual 事件循环,readline 不可用 → read_line 会弹输入框;
            # 非 TUI 时退回 sys.stdin.readline(行为不变)。
            ans = (_read_line("请输入大写 AUTO 确认(其他 = 关闭 auto)") or "").strip()
        except KeyboardInterrupt:
            ans = ""
        except Exception:
            ans = ""
        w("\n")
        if ans != "AUTO":
            os.environ["AUTO_MODE"] = ""
            os.environ["WCHAT_AUTO_MODE"] = ""
            w("✗ auto 未开启（未输入 AUTO）\n")
            sys.stdout.flush()
            return False

    ts = time.strftime("%Y%m%d-%H%M%S")
    bdir = os.path.join(ct, "auto", "backup", ts)
    try:
        os.makedirs(bdir, exist_ok=True)
    except OSError:
        pass
    alog = os.environ.get("AUTO_AUDIT_LOG") or os.path.join(ct, "auto", "audit.log")
    os.environ["AUTO_AUDIT_LOG"] = alog
    os.environ["WCHAT_AUTO_BACKUP_DIR"] = bdir
    os.environ["WCHAT_AUTO_BACKUPS"] = "0"
    audit.record(alog, "session", verdict="started", tier=tier, work_root=root,
                 backup=bdir, rollback=_git_rev())
    from wchat_py import render as _render2
    w("\n  %s✓ auto 已开启%s  %s审计 %s · 备份 %s · 关闭 /noauto%s\n\n"
      % (_render2.OK, _render2.ZERO, _render2.GREY, _show_path(alog),
         _show_path(bdir), _render2.ZERO))
    os.environ["WCHAT_AUTO_APPROVALS"] = "0"
    os.environ["WCHAT_AUTO_MARKER_ALREADY"] = "1"
    sys.stdout.flush()
    return True