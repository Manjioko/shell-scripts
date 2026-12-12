#!/usr/bin/env python3
"""launch —— **启动参数**解析(从 cli.py 切出来的纯函数)。

为什么独立成模块:`tests/layout_test.py` 有一条"cli.py 行数 ≤ 1250"的闸门
(入口文件涨到千行后,职责会悄悄回流 —— 本项目已经为这个吃过亏)。而 `parse()`
是**纯函数**:只读 argv 与几个环境变量,不设全局、不碰 IO(除了 `-sf` 的警告),
是最该先搬出去的一块。搬走它之后 cli.py 回到上限以内。

约束(改这里之前先读):
  · 返回值是**给 bash eval 的字典**,键名与 bash 侧同名,不要顺手改名;
  · `content` 是**无分隔符拼接**(bash 是 `content+="${!i}"`),`-st hello world`
    必须得到 `helloworld` —— 加空格会静默改变行为;
  · `-c`/`-u`/`-l` 是"解析期立即执行",命中就 **break**(后面的参数不再消费);
  · `--allow*` 三类授权**只能在启动时批**,这是纪律(模型不能半路自己加)。

用法同 `cli.parse(argv)`;这里保留 `cmd_parse` 供 `wchat --parse`(shellio.assign 回传)。
"""
from __future__ import annotations

import os
import sys


def parse(argv):
    """解析命令行 → 状态字典（**纯函数**，不设全局）。

    为什么返回 dict 而不是直接改全局：bash 侧的状态仍归 bash（B 第 4 步才谈所有权）。
    这里用 shellio.assign 输出赋值语句，由 bash `eval` 回去 —— 与硬墙那条回传通道同一套。
    """
    content = ""
    model = ""
    thinking = "enabled"
    forget_history = 0
    quick_mode = 0
    seen_help = 0
    action = ""
    auto_mode = ""
    mcp_enable = 0
    mcp_only = ""
    think_full = ""
    allow_ro = []
    allow_rw = []
    allow_install = []
    allow_sk = []
    allow_skrm = []
    unknown = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if not a.startswith("-"):
            # ⚠ 注意: bash 是 `content+="${!i}"` —— **无分隔符直接拼接**,
            # 所以 `-st hello world` 得到 `helloworld`。不要"顺手"加空格。
            content += a
        elif a == "-h":
            seen_help = 1
        elif a == "-f":
            forget_history = 1
        elif a == "-t":
            thinking = "enabled"
        elif a == "-tf" or a.startswith("-tf="):
            think_full = a.split("=", 1)[1] if "=" in a else "on"
        elif a == "-sf" or a.startswith("-sf="):
            # `-sf` 已并入 `-tf`:必须明说,别静默忽略(否则用户以为档位变了却毫无反应)。
            sys.stderr.write("⚠ -sf 已并入 -tf(-tf=2 展开 / -tf=1 折叠 / -tf=0 极简),本次忽略\n")
        elif a == "-p":
            model = os.environ.get("PRO_MODEL", "")
        elif a == "-dp":
            thinking = "enabled"
            model = os.environ.get("PRO_MODEL", "")
        elif a == "-c":
            # ⚠ -c/-u 不是标志, 是"解析期立即执行 + break":
            #   bash 里是 `compact_messages; break` / `print_usage; break`。
            #   所以这里只记 action 并**终止解析**(后面的参数不会被消费) ——
            #   若不 break, `-c x` 里的 x 会被当正文, 静默改变行为。
            action = "compact"
            break
        elif a == "-u":
            action = "usage"
            break
        elif a == "-l":
            action = "list_history"
            break
        elif a == "-auto" or a.startswith("-auto="):
            auto_mode = a.split("=", 1)[1] if "=" in a else "sandbox"
        elif a == "-st":
            quick_mode = 1
            forget_history = 1
        elif a == "--allow-install" or a.startswith("--allow-install=") \
                or a == "--allow-skill-install" or a.startswith("--allow-skill-install=") \
                or a == "--allow-skill-remove" or a.startswith("--allow-skill-remove="):
            # 安装面授权,**启动时一次批好**。与 --allow-write 同一条原则:
            # 让模型半路自己加名单 = 自己给自己发权限。
            #
            # ⚠ 2026-12 修:`--allow-install` 原本在 Python 侧**没有任何分支**,
            # 于是 `hardwall.py` 读的 WCHAT_INSTALL_ALLOW 永远是空 —— 白名单分支是
            # 死代码,而 `helptext` 与 H14 的拒绝文案都在向用户承诺"加这个参数就能装"。
            # 用户照做、仍然被拒,且屏幕上没有任何线索。
            #
            # 两个参数是**不同的面**,不要混:
            #   · --allow-install        → shell 里 brew/npm/pip 装包(过 H14 判据)
            #   · --allow-skill-install  → 模型的 skill 工具 install/update(落盘)
            #   · --allow-skill-remove   → 模型的 skill 工具 remove(破坏性,**默认关**)
            # 装与删分开是刻意的:破坏性动作不该跟"装"共用一个授权。
            _is_skrm = "skill-remove" in a
            _is_sk = (not _is_skrm) and "skill" in a
            if "=" in a:
                _raw = a.split("=", 1)[1]
            else:
                # 下一个参数必须是"值";`-st` 这类选项**不是值**(与 bash 的 `"$_v" != -*` 对齐,
                # 否则 `--allow-install -st` 会把 -st 当包名吃掉,静默关掉 quick 模式)。
                _raw = argv[i + 1] if i + 1 < len(argv) else ""
                if _raw.startswith("-"):
                    _raw = ""
                if _raw:
                    i += 1
            # 裸参数 / 空值 = 全开(`*`);给了值就按逗号点名。
            # 包名归一(lower)与 bash 的 `auto_install_allowed` 一致;
            # 来源**不** lower —— git 的 ref/分支名可能含大小写,改了就对不上。
            _vals = [x.strip() for x in _raw.split(",") if x.strip()] or ["*"]
            if _is_skrm:
                allow_skrm = _vals
            elif _is_sk:
                allow_sk = _vals
            else:
                allow_install = [x.lower() for x in _vals]
        elif a == "--allow" or a == "--allow-write" or a.startswith("--allow=") \
                or a.startswith("--allow-write="):
            _is_w = a.startswith("--allow-write")
            if "=" in a:
                _raw = a.split("=", 1)[1]
            else:
                _raw = argv[i + 1] if i + 1 < len(argv) else ""
                if _raw:
                    i += 1
            if _raw:
                _np = os.path.realpath(os.path.expanduser(_raw))
                (allow_rw if _is_w else allow_ro).append(_np)
        else:
            unknown.append(a)
        i += 1
    return {"content": content, "model": model, "thinking": thinking,
            "forget_history": str(forget_history),
            "quick_mode": str(quick_mode), "seen_help": str(seen_help), "action": action,
            "auto_mode": auto_mode, "unknown": " ".join(unknown),
            "think_full": think_full,
            "allow_ro": "\n".join(allow_ro), "allow_rw": "\n".join(allow_rw),
            "allow_install": "\n".join(allow_install),
            "allow_skill_install": "\n".join(allow_sk),
            "allow_skill_remove": "\n".join(allow_skrm)}


def cmd_parse(argv):
    from wchat_py.shellio import assign
    st = parse(argv)
    sys.stdout.write(assign(st))
    return 0
