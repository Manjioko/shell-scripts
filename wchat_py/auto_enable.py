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
    return ("\033[2m⚡ auto=%s · 本次会话已自动放行 %d 次 · 审计 %s · /noauto 关闭 · "
            "退出 /q\033[0m" % (tier, n, alog.replace(os.path.expanduser("~"), "~")))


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
        mcp = "已启用(%s 可用)" % (os.environ.get("MCP_USABLE") or "?")
    elif _mcp_st == "degraded":
        mcp = "已启用 · 降级(%s 可用,其余原因见启动提示)" % (os.environ.get("MCP_USABLE") or "?")
    elif _mcp_st == "lazy":
        # 惰性:工具已登记,但**没探测**。不能写"已启用"(没连上任何东西),
        # 也不能写"未启用"(工具确实在,模型看得见)。
        mcp = ("按需(首次调用 mcp_* 时才连接,不占启动时间;"
               "本会话未探测,可用性未知)")
    elif os.environ.get("MCP_REQUESTED") == "1":
        mcp = "请求了 -mcp 但**本次不可用**(见上方告警;未注册 mcp_* 工具)"
    elif os.environ.get("MCP_DISABLE") == "1":
        mcp = "已按 -no-mcp 关闭(不注册 mcp_* 通道)"
    else:
        mcp = ("未启用(不带 -mcp 时不注册 mcp_* 通道;模型仍可经 shell 自行调用,见 -h)")

    w = sys.stdout.write
    w("\n\033[1;31m═══ auto 模式:%s ═══\033[0m\n" % tier)
    w("  工作目录: %s\n" % root)
    w("  审批器:   %s(与执行模型 %s 分离)\n" % (auth, flash))
    w("  越界读:   自动放行(记入审计)\n")
    w("  越界写:   仅 %d 个 --allow-write 路径,且覆盖前备份\n" % _count_paths(allow_w))
    w("  shell N:  由终审器带 reason 复审后自动决定\n")
    w("  硬墙(任何档位都不放行): H1 提权 H2 下载即执行 H3 家目录/系统删 H4 磁盘\n")
    w("    H5 家目录配置 H6 凭据 H7 改写发布历史 H8 电源 H9 批量杀进程 H10 外发密钥 H11 系统路径\n")
    w("    H12 越界写目标 H13 目标不可解析(defaults/plutil/osascript/launchctl/钥匙串) H14 安装(默认拒,除非启动时点名)\n")
    w("    越界写(工作目录之外)按路径判据报 P1/P2/P3,与文件工具同一口径\n")
    w("  刹车: 单轮工具≤%s 次 · 单命令默认≤%ss(AI 可按需传 timeout 放宽,上限 %ss) · 自动放行配额 %s 次 · 连续拒 %s 次降级人工\n"
      % (max_rounds, cmd_to, cmd_to_max, quota, streak))
    # 安装面**如实写**。以前这两行是写死的"一律拒绝",与实际授权无关 ——
    # 档位/能力与横幅不符是本项目反复出事的形状(见 skills/wchat-auto-precheck)。
    _inst = [x for x in install.split() if x]
    if "*" in _inst:
        w("  安装面:   **全开**(⚠ 任意包名 + postinstall 以你的 uid 跑任意代码;"
          "建议改 --allow-install 点名)\n")
    elif _inst:
        w("  安装白名单: %s(只这些包名,配额 %s 次/会话;换源一律拒)\n"
          % (", ".join(_inst), os.environ.get("AUTO_MAX_INSTALLS") or "5"))
    else:
        w("  安装面:   一律拒绝(H14)。要放行请退出重启加 --allow-install 包名1,包名2\n")
    # 技能安装是**另一个面**:它走 skill 工具(install/update/remove),不经过 shell 的 H14。
    # 不写这一行,用户会以为"--allow-install 也管技能",而实际管不着。
    _ski = [x for x in (os.environ.get("WCHAT_ALLOW_SKILL_INSTALL") or "").split() if x]
    if "*" in _ski:
        w("  技能安装: **全开**(模型可装/更新任意来源;每次落盘仍逐字确认)⚠\n")
    elif _ski:
        w("  技能安装: 已授权来源 %s(点过名的免逐字确认;其余仍确认)\n" % ", ".join(_ski))
    else:
        w("  技能安装: 逐次人工确认(非交互 / auto 未点名 一律拒绝)\n")
    _skr = [x for x in (os.environ.get("WCHAT_ALLOW_SKILL_REMOVE") or "").split() if x]
    if "*" in _skr:
        w("  技能删除: **全开**(模型可删已装技能,移进 .trash 可恢复)⚠\n")
    elif _skr:
        w("  技能删除: 已授权 %s\n" % ", ".join(_skr))
    else:
        w("  技能删除: 关闭(模型不能用 skill 工具删技能;随包/手写技能一律不许模型动)\n")
    w("  MCP:      %s\n" % mcp)
    _bg_off = str(os.environ.get("WCHAT_BG_NOTIFY", "1")).strip().lower() in (
        "0", "false", "no", "off")
    if _bg_off:
        w("  后台通知: 已关闭(WCHAT_BG_NOTIFY=0;后台结束只在下次请求附注)\n")
    else:
        w("  后台通知: 空闲时自动续一轮告知后台任务结束"
          "(每个用户轮最多连续 %s 次;WCHAT_BG_NOTIFY=0 关闭)\n"
          % (os.environ.get("WCHAT_BG_NOTIFY_MAX") or "3"))
    w("  回滚点:   git %s @ %s\n\n" % (_branch(), _git_rev()))
    sys.stdout.flush()

    if os.environ.get("WCHAT_AUTO_ASSUME_YES") != "1":
        # 与其它确认块同一个形状:`└─` + 红标题 + 灰提问。
        # 这一问的答案不是 yes 而是大写 AUTO —— 那是**故意**的:开启 auto 之后
        # 敏感权限不再逐次询问,用它确保人是清醒地、主动地打下去的。
        from wchat_py.render import GREY, RED, STATUS_PREFIX, ZERO
        w("\n%s%s%s开启 auto:敏感权限不再逐次询问你%s\n"
          % (GREY, STATUS_PREFIX, RED, ZERO))
        w("%s%s请输入大写 AUTO 确认(其他任意输入 = 关闭 auto): %s"
          % (GREY, STATUS_PREFIX, ZERO))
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
            w("auto 已关闭(未输入 AUTO)\n")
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
    w("\033[1;31m  ⚡ auto 已开启\033[0m \033[2m审计: %s · 备份: %s · 关闭: /noauto\033[0m\n\n"
      % (alog, bdir))
    os.environ["WCHAT_AUTO_APPROVALS"] = "0"
    w(marker_text() + "\n")
    os.environ["WCHAT_AUTO_MARKER_ALREADY"] = "1"
    sys.stdout.flush()
    return True