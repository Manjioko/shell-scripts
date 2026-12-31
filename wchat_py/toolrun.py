#!/usr/bin/env python3
"""工具调用层:参数校验 → 横幅 → 分发执行 → 把结果文本交给会话层。

## 为什么单独一个模块

这段代码原本长在 `cli.py` 里(431 行的 `_run_tool` + 校验/横幅),而 `cli.py` 同时还是
参数解析、帮助、审批链、会话循环、配置装配的宿主 —— 结果任何一次"改工具"都要在一个
2000 行的文件里找位置,任何一次"改入口"都要担心碰坏工具。切开之后:

    cli.py     入口:参数解析 / help / main          (只做"把命令行翻译成一次会话")
    turn 逻辑  仍在 cli.py(run_turn/_call_llm,测试按名字打桩,搬走会破坏接缝)
    toolrun.py 本文件:工具协议(必填校验/横幅/分发)
    approve.py 审批与授权记账
    runtime.py 运行期配置装配

## 与其他层的两条边界(改动前先看)

1. **不碰权限裁决**:审批是 `cli._shell_approved` / `cli._auto_judge` 的职责,这里只在
   执行前调用它们。这些名字**在调用时**从 `cli` 取(不是模块级 import),因为测试
   会 `cli._auth_think = fake` 打桩 —— 模块级 import 会让打桩失效,那是"闸门绿但
   没测到"的经典形状。
2. **不碰终端渲染**:横幅文本只返回字符串,由会话层决定怎么画。
"""
import os
import sys
from wchat_py.approve import (_APPROVED_CMDS, _cmd_key, _grant_path,
                             _note_path_grants, _path_guard)
from wchat_py.imgstate import _IMG_REFS, _IMG_SEQ, _IMG_URLS
from wchat_py.render import args_preview, dim, dim_after, ellipsis, tool_banner
from wchat_py.runtime import _trunc_int


# MCP 管理类 CLI 的判定。**故意窄**:只认"操作 MCP 状态"的动词,
# 不拦业务命令(例如跑测试时命令里恰好出现 `mcporter` 字样不该被拦)。
#
# 为什么需要它:MCP 已经有正规入口 `mcp_admin`,而 shell 那条野路会出两类事故(实测):
#   ① 模型跑 `mcporter list`,mcporter 自己去读 `~/.mcporter/mcporter.json` 那份
#      **过期副本**(没有 wechat-devtools),于是误诊成"server 启动失败被过滤";
#   ② 模型 `daemon stop/restart` 会把**全机共享**的 daemon 停掉,打断别家程序。
# 它属于**产品引导**(不是硬墙红线),所以落在审批层而不是 hardwall。
_MCP_CLI_ADMIN_RE = None
_CLI_ADMIN_RE = None


def _mcp_cli_admin_re():
    """懒编译:匹配 `mcporter … daemon/list/…` 这类**管理动作**,以及针对它的 pkill。"""
    global _MCP_CLI_ADMIN_RE
    if _MCP_CLI_ADMIN_RE is None:
        import re as _re
        _MCP_CLI_ADMIN_RE = _re.compile(
            # mcporter 子命令里属于"管理/观测"的那些
            r"\bmcporter\b[^\n|;&]*\b(daemon|list|status|inspect|config|call|logs?)\b"
            # 直接跑 dist/cli.js 的形态(npx 展开后常见)
            r"|\bmcporter/dist/cli\.js\b[^\n|;&]*\b(daemon|list|status)\b"
            # 针对 mcporter / daemon 的杀进程
            r"|\bpkill\b[^\n|;&]*\bmcporter\b"
            r"|\bkillall\b[^\n|;&]*\bmcporter\b"
        )
    return _MCP_CLI_ADMIN_RE


def _cli_admin_re():
    """`wchat` 自己的**写式子命令**(2026-12 收编)。

    为什么必须收:`wchat mcp add/remove` 与 `wchat skills add/remove` 以前
    **一条都不拦**(`_is_mcp_cli_admin` 的快路径是 `if "mcporter" not in c: return False`,
    而这两条命令里根本没有 mcporter 这个词),硬墙也不拦(H14 只认包管理器动词)。
    实测后果:
      · `wchat mcp add x --command '…'` 写进清单的 command **会在下次会话真的被执行**,
        而那时人已经不在看屏幕了 —— 等于给未来埋一条无声的命令;
      · `wchat skills add/remove` 会绕过 `skill` 工具的预览 / 逐文件记账 / 专用审计
        (那正是我们刚建起来的三道护栏)。

    匹配刻意**窄**:只认"`wchat`(或 `./wchat` / `wchat_ref` / `wchat_py.cli`)
    + mcp|skills + 写式子命令"。只读子命令(`wchat mcp` / `wchat mcp list` /
    `wchat skills` / `wchat skills --seed`)一律放行 —— 收编不能变成"凡含 wchat 就拦"。
    """
    global _CLI_ADMIN_RE
    if _CLI_ADMIN_RE is None:
        import re as _re
        _wchat = r"(?:\bwchat(?:\.sh|_ref)?\b|wchat_py[./]cli\.py|\bcli\.py\b)"
        _sub = r"(?:mcp|skills)"
        _mut = r"(?:add|install|remove|rm|uninstall)"
        _CLI_ADMIN_RE = _re.compile(
            _wchat + r"[^\n|;&]*?\b" + _sub + r"\b[^\n|;&]*?\b" + _mut + r"\b")
    return _CLI_ADMIN_RE


def _cli_admin_target(cmd):
    """这条 shell 命令在**绕过正规入口**做危险动作吗?返回 target 或空串。

    target:
      · `mcp_admin` —— 在用 shell 管 MCP 运行时(daemon/list/status/pkill)。
        有正规入口 `mcp_admin`,文案指过去。
      · `mcp_config` —— 在改 MCP **清单**(`wchat mcp add/remove`)。
        正规入口是始终注册的 `mcp_manage` 工具(预览 + 人工确认 + 台账/审计);
        清单里的一条 command 会在下次会话被执行,不能走没有护栏的 shell 野路。
      · `skill_tool` —— 在用 shell 管技能(`wchat skills add/remove`)。
        有正规入口 `skill` 工具(带预览/记账/审计)。
    """
    try:
        c = cmd or ""
        # 快路径:两个关键词都不在,直接放行(绝大多数命令)。
        if "mcporter" not in c and "mcp" not in c and "skill" not in c:
            return ""
        # 先把 heredoc 的**正文**整段剥掉,再剥引号 —— **顺序不能反**。
        # 反了会踩这个坑(2026-12 实测):`<<'EOF'` 先被引号规则剥成 `<<''`,
        # 于是 heredoc 正则里的 `\w+` 匹配不到标记,正文被当成命令扫。
        # 真实后果:`git commit -F - <<'EOF'` 的提交信息里写了 "wchat mcp add",
        # 整条 commit 就被自己拦下了(本轮改动当场撞上)。
        import re as _re
        stripped = _re.sub(r"<<-?[ \t]*['\"]?(\w+)['\"]?[^\n]*\n.*?\n[ \t]*\1[ \t]*(?:\n|$)",
                           "\n", c, flags=_re.S)
        # 再剥**成对引号**包裹的整段:`echo "mcporter daemon restart" > x.md` 只是写文档,
        # 不是在操作。剥法保守:剥坏了大不了漏判(下面 fail-open)。
        stripped = _re.sub(r'"[^"\n]*"', '""', stripped)
        stripped = _re.sub(r"'[^'\n]*'", "''", stripped)

        if "wchat" in stripped or "cli.py" in stripped:
            m = _cli_admin_re().search(stripped)
            if m:
                head = m.group(0)
                return "skill_tool" if "skill" in head else "mcp_config"
        if "mcporter" in stripped and _mcp_cli_admin_re().search(stripped):
            return "mcp_admin"
        return ""
    except Exception:
        # 判定本身出错时**放行**(fail-open):这条是产品引导不是红线,
        # 判不出来就当没命中,别把正常命令卡死。
        return ""


def _is_mcp_cli_admin(cmd):
    """这条 shell 命令是不是在"用命令行绕过正规入口管理 MCP/技能"?是则 True。

    保留这个布尔入口:调用点与既有闸门都按"要不要改道"来问,不需要知道是哪一类。
    要分类文案用 `_cli_admin_target()`。
    """
    return bool(_cli_admin_target(cmd))


def _cli_redirect_text(target, auto=False):
    """把"绕过正规入口"的命令改道。三种目标各自的理由**不一样**,不能说串。

    文案要求(每条都对应一次实测踩坑):
      · 说清**真风险**,而不是"不许用 shell"这种空话;
      · 给出**具体可执行的替代动作**(否则模型会换个写法再试,白烧两轮);
      · mcp_config 那条必须说明"清单会被下次会话执行" —— 这是它比技能更危险的原因;
      · 保留 `不要用 shell 操作 MCP` 这句(既有闸门与用户都按它搜索)。
    """
    if target == "mcp_config":
        # 改清单:正规入口是始终注册的 mcp_manage 工具(不是 shell;也不再是"只能让用户跑")。
        # 文案仍须保留"下次会话真的执行"与 mcp_admin / wchat mcp add 等搜索锚点(既有闸门按字面查)。
        body = ("不要用 shell 改 MCP 清单(MCP_CONFIG)。MCP 清单管理**只有一个正规入口**:\n"
                "  · 看清单: mcp_manage action=list;运行态/健康用 mcp_admin action=status/doctor\n"
                "  · 安装: mcp_manage action=install(默认 dry_run=true 只预览;"
                "把完整 command/args/url 给用户确认后再传 dry_run=false)\n"
                "  · 移除: mcp_manage action=remove(仅本工具安装且未改动的 server,仍需用户确认)\n"
                "为什么不能走 shell:清单里的每条 `command` 会在**下次会话真的被执行** ——"
                "而那时候人已经不在看屏幕了。这等于给未来埋一条无声的命令,"
                "风险比装一段文本高一个数量级;走工具才有预览/防泄密/备份/台账/审计。\n"
                "用户仍可在终端自己执行 wchat mcp add/remove;"
                "不要直接写 ~/.ct/mcporter.json:那是凭据级路径(P1),会被硬墙拦,"
                "而且改坏了下次启动就起不来。")
    elif target == "skill_tool":
        body = ("不要用 shell 管技能(SKILL_CLI)。技能的安装/更新/删除**只有一个正规入口**:"
                "`skill` 工具。\n"
                "  · 装: skill action=install(默认只**预览**,用户同意后再传 dry_run=false)\n"
                "  · 更新: skill action=update(本地有改动会先问人)\n"
                "  · 删: skill action=remove(需单独授权;移进 .trash,不真删)\n"
                "  · 看现状: skill action=list / info\n"
                "为什么:shell 那条路没有**预览**(人看不到来源/文件数/体积/依赖)、"
                "没有逐文件 sha256 记账(以后判断不了有没有被本地改过)、"
                "也没有专用审计。而且 `wchat skills add` 会直接落盘,"
                "在 auto 档等于无人确认就装了。")
    else:
        body = ("不要用 shell 操作 MCP。MCP 的状态/诊断/启停**只有一个正规入口**:"
                "`mcp_admin` 工具。\n"
                "  · 想知道哪里坏了 → mcp_admin action=doctor\n"
                "  · 想看当前 server 与健康 → mcp_admin action=status\n"
                "  · 连不上想重连 → mcp_admin action=retry\n"
                "  · 怀疑 daemon 卡住 → mcp_admin action=restart_daemon"
                "(它会先检查这个 daemon 是不是本会话的,不是就拒绝)\n"
                "原因:mcporter 自己会去读 `~/.mcporter/mcporter.json` 那份**过期副本**"
                "(里面没有 wechat-devtools),照着它排查会得出错误结论;"
                "而且 daemon 是全机共享的,贸然 stop/restart 会打断别的程序。")
    if auto:
        # auto 档把首句换成短标签,便于模型一眼看出"这条路被挡了"。
        _tag = {"mcp_config": "[MCP_CONFIG]", "skill_tool": "[SKILL_CLI]"}.get(
            target, "[MCP_ADMIN]")
        return _tag + " " + body
    return body


def _seam():
    """取"留在 cli 的审批/记账入口"——**每次调用都重新取**,不要提到模块级。

    为什么:测试用 `cli._auth_think = fake` 打桩,若这里模块级 `from wchat_py.cli
    import _auth_think`,拿到的是打桩**之前**的函数对象,桩永远不生效 —— 现象是
    "闸门全绿但审批真去调了模型"。这就是本项目说的接口缝(seam):跨层调用只认
    名字,不认绑定时刻。
    """
    from wchat_py import cli
    return cli


_RED = "\033[1;31m"


_ZERO = "\033[0m"


GREY = "\033[2m"


ZERO = "\033[0m"


def _status(text, limit=None):
    """上屏一行"非正文"状态(已读取/已列出/已写入/已修改/后台启动…)。

    统一规则(2026-11 用户报"画面杂乱"):**只有助手正文用正常亮度**,其余一律灰化,
    与思考内容同色,并压成一行 —— 工具状态行里带文件名/行数,长路径会把行撑得很宽。

    **前缀 `└─` 是常置样式**(2026-12 用户要求):它与 shell 输出箱的收尾行
    `└─ 完成 · 共 N 行` 同一个形状,读起来就是"上一个 `⏺ 工具 · 参数` 块到此收口"。
    与 `-tf` 无关,永远在 —— 它不是内容,是结构。

    `limit=0` 表示不截断:用于"一次性告知"(如 timeout 被夹紧的说明)。
    那类文本截一半就失去意义,而它只出现一次、不会刷屏。
    """
    from wchat_py.render import STATUS_PREFIX, dim, dim_after
    s = (dim_after(STATUS_PREFIX, str(text or "").strip()) if limit is None
         else dim(str(text or "").strip(), limit))
    if s:
        # 前缀也要灰:它与后面的文字是同一行结构,一半灰一半亮会显得断掉。
        sys.stdout.write(GREY + STATUS_PREFIX + s.replace(GREY, "", 1) + "\n")
        sys.stdout.flush()


def _args_obj(args_json):
    """参数解析成 dict;不是合法 JSON 对象时返回 None(原文由 _run_tool 负责回显)。"""
    import json as _j
    try:
        a = _j.loads(args_json or "{}")
    except Exception:
        return None
    return a if isinstance(a, dict) else None


def _banner_text(name, args_json):
    """master 的工具横幅:shell 显示 'shell · 命令原文',其余 'name · args 预览'。

    空命令不许静默留白(界面留白会被当成"命令很短"),但**也不能瞎猜原因**:
    原来这里一律写"(命令为空 —— 本次调用未带 command 参数)",而真实事故里
    模型发的是 `{"cmd": "..."}` / `{"path":..., "pattern":...}` —— 参数一个字
    没少,只是**键名不对**。那句假归因把"模型写错键"说成"wchat 丢了参数",
    人和模型都被它带偏(用户据此认为工具调用被解析坏了)。所以分四种说清:
    带空 command / 缺 command 但有别的键 / 根本不是 JSON / 一个参数都没有。
    """
    from wchat_py.render import tool_banner, args_preview
    if name not in known_tools():
        # 未知工具名不做"看起来很正规"的横幅 —— 否则屏幕上那行
        # `⏺ bash_placeholder · {}` 会让人以为这是我们支持的调用。
        return tool_banner(name or "", "⚠ 未知工具名,不执行(可用:%s)"
                           % "/".join(known_tools()))
    if name == "run_shell_command":
        a = _args_obj(args_json)
        cmd = (a or {}).get("command") if a is not None else (args_json or "")
        if str(cmd or "").strip():
            # 横幅必须带**实际生效**的限时:模型能自己指定 timeout 之后,用户
            # 完全看不到"这条要等多久",既没法建立时间预期,也不知道什么时候该
            # 提前 Ctrl+C 掐掉(模型幻觉出的 600 秒会让人干坐着等)。
            # 秒数取自 `_effective_timeout` —— 与真正执行用的是同一个值,
            # 不能照抄模型传的 `timeout`(可能被上限夹紧)。
            _bg = a.get("run_in_background") if isinstance(a, dict) else None
            if _bg is True or str(_bg).lower() == "true":
                # 后台任务不受 timeout 约束(立即返回 PID),写"限时N秒"是骗人的。
                return tool_banner("shell", "后台 · %s" % cmd)
            _to, _ = _effective_timeout(a)
            return tool_banner("shell", "限时%s秒 · %s" % (_fmt_secs(_to), cmd))
        if a is None:
            why = "⚠ (参数不是合法 JSON,未执行)"
        elif "command" in a:
            why = "⚠ (命令为空:command 是空串/纯空白,未执行)"
        elif a:
            why = "⚠ (缺 command —— 本次收到的是 %s,键名不对,未执行)" % "/".join(a)
        else:
            why = "⚠ (本次调用没带任何参数,未执行)"
        # 不用红色:非正文一律灰(与思考同色),靠 `⚠` 与前缀 `未执行` 保持可辨识度。
        return tool_banner("shell", why)
    return tool_banner(name or "", args_preview(args_json or ""))


_REQUIRED_CACHE = {}
_KNOWN_CACHE = []
# 运行期动态注册的工具名(MCP 的 mcp_tools/mcp_schema/mcp_call)。
# 为什么不写进 tools_spec.json:那三个是否可用取决于 **运行时开关**(没启用 MCP 时
# 它们确实不存在),而 tools_spec 是静态清单。写死进去会让"没开 MCP 却认识 mcp_*",
# 于是模型瞎调 mcp_call 时得到的不是"没有这个工具",而是一句莫名其妙的失败。
_KNOWN_EXTRA = []


def _timeout_caps():
    """(默认秒数, 上限秒数)。上限永远不小于默认,否则夹紧逻辑会自相矛盾。"""
    try:
        default_to = float(os.environ.get("CMD_TIMEOUT", "120") or 120)
    except ValueError:
        default_to = 120.0
    try:
        max_to = float(os.environ.get("CMD_TIMEOUT_MAX", "3600") or 3600)
    except ValueError:
        max_to = 3600.0
    if max_to < default_to:
        max_to = default_to
    return default_to, max_to


def _effective_timeout(a):
    """算出这条命令**实际生效**的限时(秒),返回 (timeout, note)。

    单一真源:横幅上显示的秒数必须就是真正拿去跑的那个值。
    分两处算必然分叉 —— 模型说 `timeout: 999999`,横幅若照抄它就写着
    "限时999999秒",而实际只跑 3600s,用户的时间预期就是错的(这条横幅的
    全部意义就是给用户一个准数、好决定要不要提前掐)。
    """
    default_to, max_to = _timeout_caps()
    asked = a.get("timeout") if isinstance(a, dict) else None
    timeout, note = default_to, ""
    if asked is not None and str(asked).strip() != "":
        try:
            asked_f = float(asked)
        except (TypeError, ValueError):
            note = "(timeout 参数 %r 不是数字,已按默认 %ss 执行)" % (asked, int(default_to))
        else:
            if asked_f <= 0:
                # 0/负数当"没指定":模型常把 timeout=0 理解成"不设上限"。
                # 这里给默认值而不是 1s —— 把"不设"翻成"1 秒"会让命令必然被杀。
                timeout = default_to
            elif asked_f > max_to:
                timeout = max_to
                note = ("(timeout=%s 超过上限 %ss,已按上限执行;"
                        "更长的任务请用 run_in_background)" % (asked, int(max_to)))
            else:
                timeout = asked_f
    return timeout, note


def _fmt_secs(v):
    """120.0 -> '120';1.5 -> '1.5'。横幅上不显示没意义的小数尾巴。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return str(int(f)) if f == int(f) else ("%g" % f)


def register_known(names):
    """运行期登记额外可用的工具名(MCP 的 mcp_* 用)。

    真事故(2026-11,用户实测):MCP 明明可用、`_dispatch` 也能跑,但**横幅**这一层
    按 `known_tools()` 判"未知工具名",于是屏幕上打 `⏺ mcp_tools · ⚠ 未知工具名,不执行`,
    模型看到就去猜别的名字,连开个网页都要试五次。
    根因:登记 mcp_* 只改了 `cli._run_tool`(执行层)和 `tools.build`(schema 层),
    漏掉了**第三处**——`toolrun` 的"模型编造名字"校验。三处必须同源。
    """
    for n in names or []:
        if n and n not in _KNOWN_EXTRA:
            _KNOWN_EXTRA.append(n)
    return _KNOWN_EXTRA


def unregister_known(names):
    """撤掉运行期登记的名字(会话内关 MCP 时用)。返回撤掉后剩下的动态名。"""
    for n in names or []:
        while n in _KNOWN_EXTRA:
            _KNOWN_EXTRA.remove(n)
    return _KNOWN_EXTRA


def known_tools():
    """可用工具名集合 = tools_spec.json 声明的 + 运行期登记的(缓存)。

    用途只有一个:**在分发前认出"模型编造的工具名"**。模型偶尔会发明
    `bash_placeholder` 这种名字,旧代码会一路走到兜底,回一句
    "工具 X 尚未迁移到 Python 入口(1d 进行中)" —— 既暗示这个工具存在过,
    又不告诉模型到底有哪些工具可用,于是它会拿另一个瞎编的名字再试一次。
    """
    if not _KNOWN_CACHE:
        try:
            import json as _j
            spec_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools_spec.json")
            with open(spec_path, encoding="utf-8") as f:
                for t in _j.load(f) or []:
                    fn = (t or {}).get("function") or {}
                    if fn.get("name"):
                        _KNOWN_CACHE.append(fn["name"])
        except Exception:
            pass
    if _KNOWN_EXTRA:
        # 不并进 _KNOWN_CACHE:_KNOWN_CACHE 的语义是"静态清单",混进动态项后
        # 一旦运行期关掉 MCP(-mcp=off),这里就会继续认得 mcp_叫不存在的工具。
        return _KNOWN_CACHE + [n for n in _KNOWN_EXTRA if n not in _KNOWN_CACHE]
    return _KNOWN_CACHE


def _required_of(name):
    """从 tools_spec.json 取该工具的必填参数名(唯一真源,不在这里抄第二份)。

    为什么必须落到这里:幂等工具收到空参数时**不会报错**,只会做一件看似合理的事 ——
    `run_shell_command` 执行 `bash -c ""` 拿到 0 行输出、`read_file` 读到工作目录本身。
    用户看到的是"命令输出为空很奇怪",而真因是**参数根本没送到**。
    实测:一次工具调用只带了 `{"command": ""}`,界面显示 `⏺ shell · `(空白)、
    结果"完成 · 共 0 行",模型于是以为工具坏了、白烧一轮去排查。
    """
    if name in _REQUIRED_CACHE:
        return _REQUIRED_CACHE[name]
    req = []
    try:
        import json as _j
        spec_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools_spec.json")
        with open(spec_path, encoding="utf-8") as f:
            for t in _j.load(f) or []:
                fn = (t or {}).get("function") or {}
                if fn.get("name") == name:
                    req = list((fn.get("parameters") or {}).get("required") or [])
                    break
    except (OSError, ValueError):
        req = []
    _REQUIRED_CACHE[name] = req
    return req


def _missing_required(name, a):
    """返回缺失或为空的必填参数名列表。空串/纯空白算缺失。"""
    miss = []
    for k in _required_of(name):
        v = a.get(k)
        if v is None or (isinstance(v, str) and not v.strip()):
            miss.append(k)
    return miss


def _auto_backup(path):
    """auto 档下写文件前做一次会话备份(首次落备份,不覆盖);返回是否新增。"""
    if not (os.environ.get("AUTO_MODE") or os.environ.get("WCHAT_AUTO_MODE")):
        return False
    if not os.path.isfile(path):
        return False
    try:
        dest = os.environ.get("WCHAT_AUTO_BACKUP_DIR") or ""
        if not dest:
            return False
        os.makedirs(dest, exist_ok=True)
        rel = path.replace("+", "%2b").replace("/", "+")
        bak = os.path.join(dest, rel + ".bak")
        if os.path.exists(bak):
            return False
        import shutil as _sh
        _sh.copy2(path, bak)
        try:
            n = int(os.environ.get("WCHAT_AUTO_BACKUPS") or 0)
        except ValueError:
            n = 0
        os.environ["WCHAT_AUTO_BACKUPS"] = str(n + 1)
        return True
    except OSError:
        return False


def _trunc_for_context(text):
    """工具输出 → 进上下文的文本(唯一截断出口)。

    参数与 master 同源:`TOOL_OUTPUT_MAX_COL`(2000) / `TOOL_OUTPUT_MAX_LINES`(400)。
    组件不可用时**原样返回**(降级为不截断,不丢内容,也不炸调用链)。
    """
    if not text:
        return text
    try:
        from wchat_py.textutil import truncate_output
        return truncate_output(text,
                               _trunc_int("TOOL_OUTPUT_MAX_COL", 2000),
                               _trunc_int("TOOL_OUTPUT_MAX_LINES", 400))
    except Exception:
        return text


def _encode_variant(path, max_side, region=None):
    """裁剪/缩边/重编码交付件,返回 `(data, mime, w, h, ow, oh)`;失败 `(None,…)`。

    三条与踩过的坑对齐的约束:
      · **不需要动就原样交字节** —— 否则 JPEG 照片被重编码成 PNG,字节与画质双输;
      · **绝不放大** —— sips 的 `-Z` 在目标更大时会放大(docs 刀8 实测过),所以只在
        原图更大时才调它;PIL 侧用 `thumbnail`(只缩不放);
      · `region` 只有 PIL 能做(sips 不做百分比裁剪),所以带 region 时不走 sips 兜底。
    """
    import mimetypes
    _mime = mimetypes.guess_type(path)[0] or "image/png"
    try:
        import io
        from PIL import Image
        im = Image.open(path)
        ow, oh = im.size
        need = bool(region)
        if max_side and max_side > 0 and max(im.size) > max_side:
            need = True
        if not need:
            with open(path, "rb") as f:
                return f.read(), _mime, ow, oh, ow, oh
        if region:
            x0, y0, x1, y1 = region
            bx0, by0 = int(round(x0 * ow)), int(round(y0 * oh))
            bx1, by1 = int(round(x1 * ow)), int(round(y1 * oh))
            bx0, by0 = max(0, min(ow - 1, bx0)), max(0, min(oh - 1, by0))
            bx1, by1 = max(bx0 + 1, min(ow, bx1)), max(by0 + 1, min(oh, by1))
            im = im.crop((bx0, by0, bx1, by1))
        if max_side and max_side > 0 and max(im.size) > max_side:
            im.thumbnail((max_side, max_side))
        w, h = im.size
        buf = io.BytesIO()
        im.convert("RGB").save(buf, format="PNG")
        return buf.getvalue(), "image/png", w, h, ow, oh
    except Exception:
        pass
    if region:
        return None, "", 0, 0, 0, 0
    try:
        import shutil
        import subprocess
        import tempfile
        if shutil.which("sips"):
            g = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", path],
                               capture_output=True, text=True)
            nums = [int(x.split(":")[1]) for x in g.stdout.splitlines()
                    if "pixel" in x and x.split(":")[1].strip().isdigit()]
            if nums:
                ow, oh = nums[0], nums[1]
                if max_side and max(ow, oh) > max_side:
                    tmp = tempfile.mktemp(suffix=".png")
                    r = subprocess.run(["sips", "-Z", str(max_side), path, "--out", tmp],
                                       capture_output=True, text=True)
                    if r.returncode == 0 and os.path.isfile(tmp):
                        with open(tmp, "rb") as f:
                            data = f.read()
                        os.unlink(tmp)
                        ratio = float(max_side) / max(ow, oh)
                        return (data, "image/png", max(1, round(ow * ratio)),
                                max(1, round(oh * ratio)), ow, oh)
                with open(path, "rb") as f:
                    return f.read(), _mime, ow, oh, ow, oh
    except Exception:
        pass
    try:
        with open(path, "rb") as f:
            return f.read(), _mime, 0, 0, 0, 0
    except OSError:
        return None, "", 0, 0, 0, 0


def _run_tool(name, args_json):
    """执行一个工具。**先认出"不存在的工具名"**,再分发给各实现。"""
    import json as _json
    from wchat_py.tools_run import list_dir, read_file, grep, write_file, edit_file
    # 第一道:名字本身在不在 tools_spec.json 里。
    # 真事故:模型编了个 `bash_placeholder` 的工具名,界面照常打印
    # `⏺ bash_placeholder · {}`,结果那句话是"尚未迁移到 Python 入口(1d 进行中)"
    # —— 用户当场问"我们没有这个方法吧"。旧文案把"模型瞎编"说成"我们没移植完",
    # 既误导人,也不给模型任何"该用哪个"的信息,它会换个瞎编的名字再试。
    _known = known_tools()
    if _known and name not in _known:
        sys.stdout.write("%s⚠ 未知工具名: %s(不执行)%s\n" % (GREY, name, ZERO))
        sys.stdout.flush()
        return ("错误:没有名为 %r 的工具,这条调用无法执行(工具名是模型编造的,"
                "不是 wchat 少装了东西)。可用工具只有:%s。"
                "请改用其中一个重新发起本次调用。"
                % (name, "、".join(_known)))
    try:
        a = _json.loads(args_json or "{}")
    except Exception:
        return ("错误:工具参数不是合法 JSON(收到的原始参数:%r)。"
                "请重新发起这次工具调用,并给出完整合法的 JSON 参数。"
                % ((args_json or "")[:200],))
    if not isinstance(a, dict):
        return "错误:工具参数必须是 JSON 对象,收到 %r" % (type(a).__name__,)
    # 必填参数校验:缺了就**立刻说清楚**,不要拿空值去执行。
    # 这是"静默失败"的典型入口 —— 空命令会成功返回 0 行、空路径会读到当前目录,
    # 两者都不报错,却让调用方以为"工具出了问题"。
    _miss = _missing_required(name, a)
    if _miss:
        # 措辞与 master 对齐:bash 版在 run_shell_command 分支里有
        #   `if [[ -z "$command" ]]; then content="错误:命令参数为空,工具调用参数解析失败: ..."`
        # (legacy_wchat.sh:7331)。迁移到 Python 时**这一段漏掉了** ——
        # 于是空命令被 `bash -c ""` 执行,拿到 0 行 + rc=0,界面显示"完成",
        # 整条链看起来都正常。用户看到的就是"命令输出为空很奇怪"。
        # 这里保留 master 的原话来指路(SEARCH 时能对上),再补上"缺哪个参数"。
        _raw = _json.dumps(a, ensure_ascii=False) if a else "(空)"
        # 措辞:shell 保持 master 原话("命令参数为空"),其它工具说"参数为空"。
        # 不为了一致性把 master 那句改掉 —— 那句是排障时的搜索锚点。
        _what = "命令参数为空" if name == "run_shell_command" else "参数为空"
        # 把"收到了什么键"直接说出来:真实事故里模型发的是 {"cmd": ...},
        # 光说"缺少 command"它还会照原样再发一遍(实测多烧 1 轮)。
        _got = (";本次收到的参数键:%s" % "/".join(a)) if a else ""
        _hint = ""
        for _wrong, _right in (("cmd", "command"), ("cmdline", "command"),
                               ("command_line", "command"), ("shell", "command")):
            if _wrong in a and _right in _miss:
                _hint = ";键名疑似写错:%s 应为 %s" % (_wrong, _right)
                break
        return ("错误:%s,工具调用参数解析失败: %s"
                "(缺少必填参数:%s;工具:%s%s%s。请重新发起这次调用并补上这些参数,"
                "不要假设它们有默认值。)"
                % (_what, _raw, "/".join(_miss), name, _got, _hint))
    if name == "list_dir":
        path = a.get("path") or "."
        work_root = os.environ.get("WORK_ROOT") or os.getcwd()
        resolved = os.path.expanduser(path)
        if not os.path.isabs(resolved):
            resolved = os.path.join(work_root, resolved)
        _deny = _path_guard(resolved, "r")
        if _deny:
            return _deny
        content, status = list_dir(resolved, path)
        if status:
            _status(status)
        return content
    if name == "read_file":
        path = a.get("path") or ""
        work_root = os.environ.get("WORK_ROOT") or os.getcwd()
        resolved = os.path.expanduser(path)
        if not os.path.isabs(resolved):
            resolved = os.path.join(work_root, resolved)
        _deny = _path_guard(resolved, "r", purpose=a.get("purpose") or "")
        if _deny:
            return _deny
        content, status = read_file(resolved, path, a.get("offset"), a.get("limit"),
                                    os.environ.get("READ_MAX_CHARS", "30000"), work_root)
        if status:
            _status(status)
        return content
    if name == "grep":
        work_root = os.environ.get("WORK_ROOT") or os.getcwd()
        _gp = os.path.expanduser(a.get("path") or "")
        if _gp:
            _gp_guard = _gp if os.path.isabs(_gp) else os.path.join(work_root, _gp)
            _deny = _path_guard(_gp_guard, "r")
            if _deny:
                return _deny
        try:
            _mm_env = int(os.environ.get("GREP_MAX_MATCHES", "200"))
        except ValueError:
            _mm_env = 200
        _mm_raw = a.get("max_matches")
        if _mm_raw is None or _mm_raw == "":
            _mm = _mm_env
        else:
            try:
                _mm = int(_mm_raw)
            except (TypeError, ValueError):
                return "错误:max_matches 必须是正整数,收到 %r" % (_mm_raw,)
            if _mm <= 0:
                return "错误:max_matches 必须是正整数,收到 %r" % (_mm_raw,)
        _mm = max(1, min(_mm, 5000))
        content, status = grep(a.get("pattern") or "", _gp, _mm,
                               int(os.environ.get("GREP_MAX_COL", "500")), work_root)
        if status:
            _status(status)
        return content
    if name == "write_file":
        path = a.get("path") or ""
        work_root = os.environ.get("WORK_ROOT") or os.getcwd()
        resolved = os.path.expanduser(path)
        if not os.path.isabs(resolved):
            resolved = os.path.join(work_root, resolved)
        _deny = _path_guard(resolved, "rw")
        if _deny:
            return _deny
        _auto_backup(resolved)
        content, status = write_file(resolved, path, a.get("content") or "", work_root)
        if status:
            _status(status)
        return content
    if name == "edit_file":
        path = a.get("path") or ""
        work_root = os.environ.get("WORK_ROOT") or os.getcwd()
        resolved = os.path.expanduser(path)
        if not os.path.isabs(resolved):
            resolved = os.path.join(work_root, resolved)
        _deny = _path_guard(resolved, "rw")
        if _deny:
            return _deny
        _auto_backup(resolved)
        content, status = edit_file(resolved, path, a.get("old_string") or "",
                                    a.get("new_string") or "", work_root)
        if status:
            _status(status)
        return content
    if name == "read_image":
        import base64 as _b64
        import json as _json
        from wchat_py import imgstate as _ist
        _p = os.path.expanduser(a.get("path") or "")
        if not os.path.isabs(_p):
            _p = os.path.join(os.environ.get("WORK_ROOT") or os.getcwd(), _p)
        if not os.path.isfile(_p):
            return "错误:文件不存在: %s" % (a.get("path") or "")
        _ext = os.path.splitext(_p)[1].lower()
        if _ext not in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"):
            return "错误:不是支持的图片格式(仅 JPEG/PNG/GIF/WebP/BMP): %s" % a.get("path")
        # 授权必须先于哈希:content_fp 是一次完整的内容读取,挪到授权前面等于放水
        _deny = _path_guard(_p, "r")
        if _deny:
            return _deny

        # ── 交付档位:默认 IMG_INLINE_MAX_SIDE;模型可按用途选档(P2)──
        # 为什么要让模型选:同一张图"看丝印线号"要 2048,"看整体布局"768 就够。
        # 这是唯一能同时省钱和保精度的维度(比调总预算更根本)。
        _lim = _ist.env_int("IMG_INLINE_MAX_SIDE", 2048)
        _detail = str(a.get("detail") or "").lower()
        _DETAIL = {"low": 768, "mid": 1024, "medium": 1024, "high": 2048}
        if a.get("max_side"):
            try:
                _lim = max(64, int(a.get("max_side")))
            except (TypeError, ValueError):
                pass
        elif _detail in _DETAIL:
            _lim = _DETAIL[_detail]
        # 区域裁剪(P2):[x0,y0,x1,y1] 归一化 0..1;"只看左上角"不必重挂整张
        _region = a.get("region")
        _rg = None
        if isinstance(_region, (list, tuple)) and len(_region) == 4:
            try:
                _rg = tuple(max(0.0, min(1.0, float(v))) for v in _region)
                if _rg[2] <= _rg[0] or _rg[3] <= _rg[1]:
                    _rg = None
            except (TypeError, ValueError):
                _rg = None
        _tier = "%s@%s" % (_lim, ("%.3f,%.3f,%.3f,%.3f" % _rg) if _rg else "-")

        # ── 去重:键 = 内容指纹 + 档位(不是路径),见 imgstate 文件头 ──
        _fp = _ist.content_fp(_p, _tier)
        _st = _ist.find_live(_fp)
        if _st is not None and not _st.get("gone"):
            if not _st.get("recheck"):
                _st["recheck"] = True
                _rid = _st.get("ref")
                _status("🖼 同一张图已在上下文(引用号 %s),未重复挂载" % _rid)
                sys.stdout.flush()
                return ("read_image: %s —— 这张图本会话已经给过你了(见引用号 %s 所在的那条消息),"
                        "本次不再重复挂载。请回看那条消息里的画面作答;若那里已看不到图片本体"
                        "(例如它被回收过),再调用一次本工具,我会收回旧引用并重新挂载。"
                        % (a.get("path") or _p, _rid))
            # 两次原则:第二次信模型的感知自述,收回旧引用并**发新号**重挂(I2 旧号不复活)
            _ist.drop_ref(_st.get("ref"), "two-strikes")
            _status("♻ 收回旧引用 #%d 并重新挂载(两次原则)" % (_st.get("id") or 0))
            sys.stdout.flush()

        _st = _ist.put_state(_fp, _ist.new_state("tool", _p))

        # ── 编码交付件(裁剪 → 缩边 → 重编码;不需要动就原样交字节)──
        _data, _mime, _w, _h, _ow, _oh = _encode_variant(_p, _lim, _rg)
        if _data is None:
            _ist.drop_state(_st)
            return "错误:读取图片失败: %s" % (a.get("path") or _p)

        # ── 字节护栏(P1):单张交付件超 IMG_LIVE_MAX_BYTES 就沿降档阶梯再压;
        # 压到最小档仍超上限才拒绝(带上旋钮名),绝不放一张超大图进请求 ──
        _cap = _ist.env_int("IMG_LIVE_MAX_BYTES", 12 * 1024 * 1024)
        if _cap > 0 and (len(_data) + 2) // 3 * 4 > _cap:
            from wchat_py import img as _imgmod
            _ladder = _imgmod.inline_sides(
                str(_lim),
                os.environ.get("IMG_INLINE_SHRINK", "1"),
                os.environ.get("IMG_INLINE_SHRINK_LADDER", "1536 1024 768")).split()
            _fitted = False
            for _s in _ladder[1:]:
                try:
                    _si = int(_s)
                except ValueError:
                    continue
                _d2, _m2, _w2, _h2, _o2w, _o2h = _encode_variant(_p, _si, _rg)
                if _d2 is None:
                    continue
                if (len(_d2) + 2) // 3 * 4 <= _cap:
                    _data, _mime, _w, _h, _ow, _oh, _lim = _d2, _m2, _w2, _h2, _o2w, _o2h, _si
                    _fitted = True
                    break
            if not _fitted:
                _ist.drop_state(_st)
                return ("错误:图片过大,压到最长边 %spx 后 base64 仍超 IMG_LIVE_MAX_BYTES"
                        "(%d 字节)。请先在本机缩小该图,或调小 IMG_INLINE_MAX_SIDE 后重试: %s"
                        % ((_ladder[-1] if len(_ladder) > 1 else _lim), _cap, a.get("path") or _p))

        _side = max(_w or 0, _h or 0)
        _st["side"] = _side
        _disp = a.get("path") or _p
        if _rg:
            _status("🖼 已按区域裁剪 %s(交付 %dx%d,档位 %dpx)" % (_disp, _w, _h, _lim))
        elif _ow and _oh and (_w < _ow or _h < _oh):
            _status("🖼 原图已交给主模型 %s(已缩到 %spx)" % (_disp, _side))
        else:
            _status("🖼 原图已交给主模型 %s(交付 %dx%d,与原文件同尺寸)"
                    % (_disp, _w or _ow, _h or _oh))
        sys.stdout.flush()
        _url = "data:%s;base64,%s" % (_mime, _b64.b64encode(_data).decode())
        _IMG_URLS[_st["ref"]] = _url
        return "IMGJSON:" + _json.dumps(
            {"url": _url, "path": _p, "ref": _st["ref"],
             "text": "已读取图片 #%d: %s(档位 %d px)" % (_st["id"], _p, _side)},
            ensure_ascii=False)

    if name == "memory":
        # 项目记忆。写盘在**进程内**(见 memory.py 文件头):`~/.ct/memory` 在工作根
        # 之外,走 write_file 会在 auto 档被拒、非 auto 档每次弹确认 —— "存一条记忆
        # 要用户点一次 y" = 没人用。
        from wchat_py import memory as _mem
        try:
            return _mem.tool_run(a)
        except _mem.MemoryError_ as _e:
            return "错误: %s" % _e
    if name == "skill":
        # 技能管理(install/update/remove/list/info)。护栏全在 skill_tool 自己身上
        # (授权/确认/审计/配额)—— 硬墙只在 run_shell_command 与文件工具里跑,
        # 工具路线**绕过**它,不能指望兜底。
        from wchat_py import skill_tool as _st
        return _st.run(a)
    if name == "mcp_manage":
        # MCP 清单管理(始终注册,不依赖 MCP 是否启用/ensure_ready)。护栏在 mcp_manage 自己身上:
        # 默认 dry_run 预览 + auto 拒绝 + 人工确认 + 复用 mcp_cmd 写盘 + 安装台账 + 审计。
        from wchat_py import mcp_manage as _mm
        return _mm.run(a)
    if name == "mcp_admin":
        # 运行态诊断/重试/重启:始终注册(静态 tools_spec),MCP 故障时也能用。
        from wchat_py import mcp_admin as _ma
        from wchat_py import mcp_boot as _mbc
        return _mbc._cap_output(_ma.run(str(a.get("action") or "status"), a),
                                _mbc._result_cap())
    if name == "read_skill":
        from wchat_py import skill as _sk
        # 按项目→全局优先级解析(与 system 中「可用技能列表」的 [项目]/[全局] 标记一致)
        _r = _sk.read_skill_scoped(a.get("name") or "",
                                   read_max=os.environ.get("SKILL_READ_MAX", "20000"),
                                   external=os.environ.get("SKILLS_DIR_EXTERNAL", "0"))
        return _r.get("content", "")
    if name == "background_processes":
        from wchat_py import bgproc as _bgproc
        return _bgproc.describe_for_model()
    if name == "web_fetch":
        import re as _re
        import urllib.request as _ur
        import urllib.error as _ue
        from wchat_py import webs as _webs
        _url = a.get("url") or ""
        if not (_url.startswith("http://") or _url.startswith("https://")):
            return "错误:url 必须以 http:// 或 https:// 开头: %s" % _url
        _req = _ur.Request(_url, headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                          "AppleWebKit/537.36"})
        try:
            _maxb = int(os.environ.get("WEB_FETCH_MAX_BYTES") or 2 * 1024 * 1024)
        except (TypeError, ValueError):
            _maxb = 2 * 1024 * 1024
        _trunc_b = False
        _ct = ""
        try:
            with _ur.urlopen(_req, timeout=30) as _r:
                try:
                    _hd = getattr(_r, "headers", None)
                    if _hd is not None:
                        _ct = _hd.get("Content-Type", "") or ""
                except Exception:
                    _ct = ""
                try:
                    _rawb = _r.read(_maxb + 1) if _maxb > 0 else _r.read()
                except TypeError:
                    # 测试桩/旧响应对象只实现无参 read()
                    _rawb = _r.read()
                if _maxb > 0 and len(_rawb) > _maxb:
                    _rawb = _rawb[:_maxb]
                    _trunc_b = True
        except _ue.HTTPError as _e:
            return _webs.fetch_error(str(_e.code), _url)
        except Exception:
            return _webs.fetch_error("000", _url)
        # 纯 Python 渲染(替代 w3m):保留 pre 缩进,并按页面 charset 解码
        _raw = _webs.decode_html(_rawb, _ct)
        _txt = _webs.html_to_text(_raw)
        if _trunc_b:
            _txt += "\n(网页响应超过 %d 字节,已截断原始 HTML)" % _maxb
        # 旧 bash 有 WEB_MAX_CHARS=20000 的按行截断;Python 迁移后曾丢失,整页文本会
        # 一次性进上下文并在后续每个请求重发。恢复上限(新名优先,兼容旧名)。
        try:
            _wmax = int(os.environ.get("WEB_FETCH_MAX_CHARS")
                        or os.environ.get("WEB_MAX_CHARS") or 20000)
        except (TypeError, ValueError):
            _wmax = 20000
        if _wmax > 0 and len(_txt) > _wmax:
            _acc, _out = 0, []
            for _ln in _txt.splitlines():
                if _acc + len(_ln) + 1 > _wmax:
                    break
                _out.append(_ln)
                _acc += len(_ln) + 1
            _part = "\n".join(_out) or _txt[:_wmax]
            _txt = ("🌐 %s · 内容过长仅返回前 %d 字符(原 %d 字符):\n\n%s"
                    % (_url, _wmax, len(_txt), _part))
        return _txt
    if name == "web_search":
        import json as _json
        import urllib.request as _ur
        from wchat_py import webs as _webs
        _prov = os.environ.get("WEB_SEARCH_PROVIDER", "none")
        if _prov in ("", "none"):
            return "错误:当前接口未启用原生联网(web_search)。请改用 web_fetch 抓指定网页。"
        _q = a.get("query") or a.get("keyword") or ""
        _body = _webs.build_body(_prov, _q, os.environ.get("FLASH_MODEL", ""))
        if not _body:
            return "错误:联网参数构建失败(provider=%s)" % _prov
        _key = os.environ.get("API_KEY") or os.environ.get("WCHAT_API_KEY") or ""
        _hdrs = {"Content-Type": "application/json", "Authorization": "Bearer " + _key,
                 "api-key": _key}
        _req = _ur.Request(os.environ.get("BASE_URL", ""),
                           data=_json.dumps(_body).encode("utf-8"), headers=_hdrs)
        try:
            with _ur.urlopen(_req, timeout=int(os.environ.get("WEB_SEARCH_TIMEOUT", "90"))) as _r:
                _resp = _json.loads(_r.read().decode("utf-8", "replace"))
        except Exception as _e:
            return "错误:联网搜索失败: %s" % _e
        try:
            return _resp["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError):
            return "错误:联网搜索返回格式异常"
    if name == "text_to_speech":
        import json as _json
        import urllib.request as _ur
        from wchat_py import tts as _tts
        _text = a.get("text") or ""
        if not str(_text).strip():
            return "错误:text 为空,没有可合成的文本"
        _style = a.get("style") or ""
        _fmt = (a.get("format") or os.environ.get("TTS_FORMAT") or "wav")
        if _fmt != "wav":                       # v1 只做非流式 wav
            return "错误:v1 只支持 format=wav(收到 %r)" % _fmt
        # TTS_BASE_URL **原样使用,不做任何兜底/拼接**;provider 由它的 host 判定(deepseek / mimo)。
        _url = (os.environ.get("TTS_BASE_URL") or "").strip()
        if not _url:
            return ("错误:未配置 TTS_BASE_URL。请不要重试,把这条告诉用户:需要在 ~/.ct/config 设置 "
                    "TTS_BASE_URL 为供应商的**完整** TTS 端点"
                    "(mimo: https://api.xiaomimimo.com/v1/chat/completions;"
                    "deepseek: https://api.deepseek.com/v1/tools/tts);由用户决定补全还是放弃。")
        _provider = _tts.detect_provider(_url)
        if _provider == "deepseek":
            # DeepSeek TTS:无 model、无风格、无复刻;voice_id = stella/tide(默认 stella)。
            _voice = (a.get("voice") or os.environ.get("TTS_VOICE") or _tts.DEEPSEEK_DEFAULT_VOICE)
            _voice_disp = _voice
            _model = "deepseek-tts"              # 仅显示用
        else:
            # mimo:TTS_MODEL **必填、无默认**(模型名决定行为:含 clone=复刻,否则普通)。
            _model = (os.environ.get("TTS_MODEL") or "").strip()
            if not _model:
                return ("错误:未配置 TTS_MODEL,无法提供语音合成服务。请不要重试,提示用户在 ~/.ct/config 设置 "
                        "TTS_MODEL(普通:如 mimo-v2.5-tts;声音复刻:如 mimo-v2.5-tts-voiceclone),由用户决定。")
            if _tts.is_voice_clone_model(_model):
                _sample = (os.environ.get("TTS_VOICE_SAMPLE") or "").strip()
                if not _sample:
                    return ("错误:TTS_MODEL=%s 是声音复刻模型,但未配置 TTS_VOICE_SAMPLE(本地 wav/mp3 样本路径)。"
                            "请不要重试,提示用户补充 TTS_VOICE_SAMPLE 后再试,由用户决定。" % _model)
                try:
                    _voice = _tts.build_voice_datauri(_sample)
                except Exception as _e:         # noqa: BLE001
                    return ("错误:声音复刻样本读取失败: %s。请不要重试,提示用户完善 TTS_VOICE_SAMPLE"
                            "(路径/格式 wav·mp3/大小)后再试,由用户决定。" % _e)
                _voice_disp = "复刻音色(%s)" % _model   # 显示用;**绝不把 data-uri 回显**
            else:
                if "voicedesign" in _model.lower():
                    return ("错误:暂不支持 voicedesign 模型(%s)。请不要重试,提示用户改用普通模型"
                            "(如 mimo-v2.5-tts)或声音复刻模型(如 mimo-v2.5-tts-voiceclone)。" % _model)
                _voice = (a.get("voice") or os.environ.get("TTS_VOICE") or _tts.DEFAULT_VOICE)
                _voice_disp = _voice
        _key = _tts.resolve_key()
        if not _key:
            return ("错误:未配置 TTS key。请不要重试,把这条告诉用户:需要在 ~/.ct/config 设置 "
                    "TTS_API_KEY(该供应商的 key),或把主对话切到同一供应商的组;由用户决定继续还是放弃。")
        _body = _tts.build_body_for(_provider, _model, _text, _voice, _style, _fmt)
        _hdrs = {"Content-Type": "application/json", "Authorization": "Bearer " + _key}
        if _provider != "deepseek":
            _hdrs["api-key"] = _key            # mimo 网关兼容头;deepseek 不需要
        _req = _ur.Request(_url, data=_json.dumps(_body, ensure_ascii=False).encode("utf-8"),
                           headers=_hdrs)
        try:
            with _ur.urlopen(_req, timeout=int(os.environ.get("TTS_TIMEOUT", "120"))) as _r:
                _raw = _r.read()
        except Exception as _e:                 # noqa: BLE001 —— HTTPError/URLError/超时都归一
            _code = getattr(_e, "code", None)
            try:
                _bodytxt = _e.read().decode("utf-8", "replace")[:300]      # HTTPError 的响应体
            except Exception:
                _bodytxt = ""
            _detail = ("HTTP %s" % _code) if _code else repr(_e)
            if _bodytxt.strip():
                _detail += " · " + " ".join(_bodytxt.split())
            # 明确要求:不重试、不猜别的地址,把真实错误交给用户定夺。
            return ("错误:调用 TTS 接口失败(%s)。当前 TTS_BASE_URL = %s。"
                    "**不要重试,也不要猜测或改用别的地址**;请把这条错误如实告诉用户,"
                    "让用户决定是补充/修正 TTS_BASE_URL 还是放弃本次语音合成。"
                    % (_detail, _url))
        if _provider == "deepseek":
            # DeepSeek 返回**裸音频字节**(audio/wav);200 下拿到的就是音频。空 → 报错。
            if not _raw:
                return ("错误:DeepSeek TTS 返回空音频。请不要重试,把这条告诉用户,由用户决定是否检查配置后重来或放弃。")
            # 极少数情况 200 却回 JSON 文本(错误),识别出来给出可读信息。
            if _raw[:1] == b"{" and len(_raw) < 2000:
                try:
                    _json.loads(_raw.decode("utf-8", "replace"))
                    return ("错误:DeepSeek TTS 返回了文本而非音频: %s。请不要重试,"
                            "把这条告诉用户,由用户决定。" % _raw.decode("utf-8", "replace")[:200])
                except Exception:
                    pass
            _audio = _raw
        else:
            try:
                _resp = _json.loads(_raw.decode("utf-8", "replace"))
                _audio = _tts.parse_audio(_resp)
            except Exception as _e:             # noqa: BLE001
                return ("错误:%s。接口返回了内容但取不到音频。请不要重试,"
                        "把这条告诉用户,由用户决定是否检查 TTS_BASE_URL/模型后重来或放弃。" % _e)
        _op = a.get("out_path") or ""
        if _op:
            _op = os.path.expanduser(_op)
            if not os.path.isabs(_op):
                _op = os.path.join(os.environ.get("WORK_ROOT") or os.getcwd(), _op)
        else:
            _op = _tts.default_out_path(os.environ.get("WORK_ROOT") or os.getcwd())
        _deny = _path_guard(_op, "rw")           # 与 write_file 同一道越界写闸
        if _deny:
            return _deny
        try:
            _dir = os.path.dirname(_op)
            if _dir:
                os.makedirs(_dir, exist_ok=True)
            with open(_op, "wb") as _f:
                _f.write(_audio)
        except Exception as _e:                 # noqa: BLE001
            return "错误:写入音频文件失败: %s" % _e
        # 回给模型的文案里**绝不能带样本 data-uri**(那是几 MB 的声纹 base64,会进对话/日志)。
        return _tts.fmt_result(_op, len(_audio), _voice_disp, _model)
    if name == "audio_to_subtitle":
        # 音频 → 字幕。与 text_to_speech 零耦合;纯逻辑在 subtitle.py,重依赖 ASR 走子进程。
        import json as _json
        import subprocess as _sp
        import importlib.util as _ilu
        from wchat_py import subtitle as _sub
        if (os.environ.get("SUBTITLE_ENABLE") or "on").lower() in ("off", "0", "false", "no"):
            return ("错误:字幕功能已停用(SUBTITLE_ENABLE=off)。请不要重试,"
                    "提示用户在 ~/.ct/config 改回 on(或删掉该项)后重来。")
        _audio = os.path.expanduser(str(a.get("audio_path") or "").strip())
        if not _audio:
            return "错误:audio_path 为空,没有可转字幕的音频"
        if not os.path.isabs(_audio):
            _audio = os.path.join(os.environ.get("WORK_ROOT") or os.getcwd(), _audio)
        _deny = _path_guard(_audio, "r")
        if _deny:
            return _deny
        if not os.path.isfile(_audio):
            return "错误:音频文件不存在: %s" % _audio
        _ext = os.path.splitext(_audio)[1].lower()
        if _ext != ".wav":
            return ("错误:v1 只支持 wav 音频(收到 %r)。TTS 产物即 wav,请提供 wav 文件。"
                    % (_ext or "无扩展名"))
        _fmt = str(a.get("out_format") or "srt").lower()
        try:
            _sub.serialize([], _fmt)          # 提前校验格式串
        except ValueError as _e:
            return "错误:%s" % _e
        _sp_mode = str(a.get("split") or "punctuation").lower()
        if _sp_mode not in ("punctuation", "sentence", "none"):
            return "错误:split 只支持 punctuation/sentence/none(收到 %r)" % _sp_mode
        _keep = a.get("keep_punct")
        _keep = _keep is True or str(_keep).lower() in ("1", "true", "yes", "on")
        try:
            _mc = int(a.get("max_chars") or 18)
        except (TypeError, ValueError):
            _mc = 18
        try:
            _gap = float(a.get("gap") or 0)
        except (TypeError, ValueError):
            _gap = 0.0
        _text = a.get("text") or ""
        _model = str(a.get("asr_model") or os.environ.get("SUBTITLE_ASR_MODEL") or "small")
        _lang = str(a.get("lang") or os.environ.get("SUBTITLE_LANG") or "zh")
        _model_dir = os.environ.get("SUBTITLE_MODEL_DIR") or os.path.join(
            os.environ.get("CT_HOME") or os.path.join(os.environ.get("HOME") or "", ".ct"),
            "asr", "models")
        _model_dir = os.path.expanduser(_model_dir)
        # ① 依赖探测:只探测不导入(主进程绝不 import ctranslate2)
        if _ilu.find_spec("faster_whisper") is None:
            return ("错误:字幕能力未启用(缺 faster-whisper)。请不要重试,把这条告诉用户:"
                    "执行 `python3 wchat_py/installdeps.py --subtitle` 启用(可交由你代为执行)。")
        # ② 模型探测:缺就提示预下载,工具内绝不静默下载
        if not _sub.model_present(_model_dir, _model):
            return ("错误:字幕模型未就绪(档位=%s)。请不要重试,把这条告诉用户:"
                    "执行 `python3 wchat_py/installdeps.py --subtitle --model %s` 下载模型"
                    "(约几百 MB),或改用已有档位;可交由你代为执行。" % (_model, _model))
        # ③ 起子进程跑 ASR(主进程不加载模型)
        _runner = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "wchat_py", "_run.py")
        _env = dict(os.environ)
        _env["SUBTITLE_MODEL_DIR"] = _model_dir
        try:
            _pr = _sp.run([sys.executable, _runner, "subtitle_asr", _audio, _model, _lang, _model_dir],
                          capture_output=True, text=True,
                          timeout=int(os.environ.get("SUBTITLE_TIMEOUT", "600")), env=_env)
        except Exception as _e:               # noqa: BLE001
            return "错误:启动语音识别失败: %s。不要重试,把这条告诉用户,由用户决定。" % _e
        if _pr.returncode != 0:
            _err = (_pr.stderr or "").strip()[-400:]
            return ("错误:语音识别失败(rc=%s): %s。不要重试,把这条告诉用户,由用户决定。"
                    % (_pr.returncode, _err))
        try:
            _asr = _json.loads(_pr.stdout or "{}")
        except Exception:                     # noqa: BLE001
            return "错误:语音识别返回格式异常。不要重试,把这条告诉用户,由用户决定。"
        _dur = float(_asr.get("duration") or 0.0)
        try:
            _maxs = int(os.environ.get("SUBTITLE_MAX_SECONDS", "3600"))
        except ValueError:
            _maxs = 3600
        if _maxs > 0 and _dur > _maxs:
            return "错误:音频时长 %.0fs 超过上限 %ds(SUBTITLE_MAX_SECONDS)。请分割后再试。" % (_dur, _maxs)
        _words = _asr.get("words") or []
        _segs = _asr.get("segments") or []
        # ④ 组条目:有原稿=对齐(文字=原稿逐字);无原稿=转写(按识别句段)
        if str(_text).strip():
            _phrases = _sub.split_phrases(_text, _sp_mode, _keep, _mc)
            _ct = _sub.char_times_from_words(_words)
            _times = _sub.align_phrases(_phrases, _ct)
            if not _times:
                return "错误:无法对齐(识别不到语音或原稿为空)。请检查音频是否含人声、原稿是否为空。"
            _items = [(st, en, ph) for (st, en), ph in zip(_times, _phrases)]
            _mode = "对齐"
        else:
            if not _segs:
                return "错误:未检测到语音(音频可能为空或全静音)。"
            _items = []
            _trim = "，。、；：！？,.!?;:～~…— "
            for _s in _segs:
                _st = float(_s.get("start") or 0)
                _en = float(_s.get("end") or 0)
                _tx = (_s.get("text") or "").strip()
                if not _tx:
                    continue
                _parts = _sub.split_phrases(_tx, _sp_mode, _keep, _mc)
                if len(_parts) <= 1:
                    _items.append((_st, _en, _tx if _keep else _tx.rstrip(_trim)))
                else:
                    _tot = sum(max(1, _sub.spoken_count(p)) for p in _parts) or 1
                    _acc = 0
                    for p in _parts:
                        _w = max(1, _sub.spoken_count(p))
                        _a = _st + (_en - _st) * (_acc / _tot)
                        _b = _st + (_en - _st) * ((_acc + _w) / _tot)
                        _items.append((_a, _b, p))
                        _acc += _w
            _mode = "转写"
            if not _items:
                return "错误:未检测到语音。"
        # ⑤ 无缝衔接 + 条间空档
        _times2 = _sub.continuous([(x[0], x[1]) for x in _items])
        _times2 = _sub.apply_gap(_times2, _gap)
        _items = [(st, en, x[2]) for (st, en), x in zip(_times2, _items)]
        # ⑥ 落盘(与 write_file 同一道越界写闸)
        _op = a.get("out_path") or ""
        if _op:
            _op = os.path.expanduser(_op)
            if not os.path.isabs(_op):
                _op = os.path.join(os.environ.get("WORK_ROOT") or os.getcwd(), _op)
        else:
            _op = _sub.default_out_path(os.environ.get("WORK_ROOT") or os.getcwd(), _audio, _fmt)
        _deny = _path_guard(_op, "rw")
        if _deny:
            return _deny
        try:
            _dir = os.path.dirname(_op)
            if _dir:
                os.makedirs(_dir, exist_ok=True)
            with open(_op, "w", encoding="utf-8", newline="\n") as _f:
                _f.write(_sub.serialize(_items, _fmt))
        except Exception as _e:               # noqa: BLE001
            return "错误:写入字幕文件失败: %s" % _e
        _span = (_items[-1][1] if _items else 0.0)
        return _sub.fmt_result(_op, len(_items), _span, _mode, _model)
    if name == "run_shell_command":
        from wchat_py import audit as _audit
        cmd = a.get("command") or ""
        from wchat_py.hardwall import detail as _hd_detail
        from wchat_py.auto_enable import current_mode as _current_mode
        _amode = _current_mode()
        _auto = _amode in ("full", "sandbox")
        if os.environ.get("WCHAT_TRACE") == "1":
            sys.stderr.write("TRACE shell auto=%r mode=%r cmd=%.20s\n"
                             % (_auto, os.environ.get("AUTO_MODE"), cmd)); sys.stderr.flush()
        _r, _s, _m = _hd_detail(cmd, _auto)
        _hd_approved = False
        if os.environ.get("WCHAT_TRACE") == "1":
            sys.stderr.write("TRACE hd r=%r s=%r m=%.30r\n" % (_r, _s, _m)); sys.stderr.flush()
        if _r:
            if _auto:
                # 屏幕上只给"哪条规则 + 命中什么":用户明确说过两个问题 ——
                # ①内容被摊开(画面乱) ②看不到依据。命令正文由上面那行 `⏺ shell`
                # 横幅负责,处置话术是**给模型的**(走下面的返回值),都不上屏。
                # 形状与人工确认块一致(auto 只是没有"等你回答"那一行)。
                from wchat_py.render import reject_line as _reject, mark_of as _mark2
                _reject("⛔ 硬墙拒绝(规则 %s)" % _r, mark=_mark2(_m))
                _audit.record(os.environ.get("AUTO_AUDIT_LOG", ""), "shell",
                              rule=_r, verdict="auto_deny", cmd=cmd)
                return ("[硬墙 %s] %s" % (_r, _m))
            # 非 auto:master 保留人的最终裁量权——升级为严格确认(逐字 yes),
            # 而不是代码层直接拒(否则与 master 行为不一致)。
            # 屏幕上只给"哪条规则 + 命中什么";`_m` 里的处置建议是**给模型的**,
            # 不上屏,改由下面的返回值带给模型。
            from wchat_py.render import confirm_block as _confirm, mark_of as _mark
            if not _confirm("高危命令(规则 %s)" % _r, mark=_mark(_m), strict=True):
                _audit.record(os.environ.get("AUTO_AUDIT_LOG", ""), "shell",
                              rule=_r, verdict="human_no", cmd=cmd)
                return ("用户拒绝执行高危命令(规则 %s): %s\n%s\n"
                        "请换方案,或把命令告知用户请他手动执行。"
                        % (_r, cmd, (_m or "").strip()))
            # 人已逐字 yes → 直接执行。**绝不能再走审批器**:
            # 下面若残留一个 N 判定,会紧接着再弹一次"是否执行?"把刚批的命令又问一遍
            # (实测:每次都变成"硬墙 yes" + "人工确认 y" 两道)。master 用 hd_approved=1 挡住。
            _hd_approved = True
            _audit.record(os.environ.get("AUTO_AUDIT_LOG", ""), "shell",
                          rule=_r, verdict="human_yes", cmd=cmd)
            # 人工批过的命令同样要把外部路径落账,否则随后对同一目录的读还要再问
            _note_path_grants(cmd, "rw")

        # ── 绕过正规入口的命令改道(产品引导,不是硬墙红线)──────────────
        # 为什么放在硬墙**之后**、审批/auto 裁决**之前**:
        #   · 硬墙是"代码级红线"(如 pkill 主进程),该拦的仍由它拦;
        #   · 这条是**产品引导**:这一类动作已经有正规入口,让模型用 shell 跑
        #     只会出事故(每一条都是实测):
        #       ① `npx mcporter list` 读 `~/.mcporter` 过期副本 → 误诊成"server 被过滤";
        #       ② `mcporter daemon stop` 把全机共享 daemon 停掉,打断别家程序;
        #       ③ `wchat mcp add x --command …` 写进清单的 command **下次会话真的执行**
        #          (2026-12 收编前**完全没人拦**);
        #       ④ `wchat skills add/remove` 绕过 skill 工具的预览/记账/审计(同上)。
        #   · 放在审批之前,是为了**不去花一次审批模型调用**(那也算钱),
        #     而且理由在本地就能说准。
        # 判定故意**窄**:只认"写式管理子命令",只读的照常放行。
        _target = _cli_admin_target(cmd)
        if _target and not _auto:
            _audit.record(os.environ.get("AUTO_AUDIT_LOG", ""), "shell",
                          rule=("SKILL_CLI" if _target == "skill_tool" else "MCP_ADMIN"),
                          verdict="human_no", cmd=cmd)
            return _cli_redirect_text(_target)
        if _target:
            # auto/无人值守档:同样改道。这里不弹确认(无人值守没人回答),
            # 直接给模型一句可执行的替代动作,让它自己换路。
            _audit.record(os.environ.get("AUTO_AUDIT_LOG", ""), "shell",
                          rule=("SKILL_CLI" if _target == "skill_tool" else "MCP_ADMIN"),
                          verdict="auto_deny", cmd=cmd)
            return _cli_redirect_text(_target, auto=True)
        if _auto:
            from wchat_py.render import STATUS_PREFIX as _SP
            _av, _ars = _seam()._auth_think(cmd)
            if _av != "Y":
                _v, _rs = _seam()._auto_judge(cmd, reason=(a.get("reason", "") if isinstance(a, dict) else ""))
                if _v == "Y":
                    _seam()._bump_auto()
                    # 一律"理由在前、命令不回显":这条是屏幕提示,命令正文对用户没信息量
                    # (他刚看过横幅那一行),而**判据**才是他要核对的。
                    sys.stdout.write("%s%sauto 终审放行:%s%s\n"
                                     % (GREY, _SP, dim(_rs or "无理由", 0), ZERO))
                    _audit.record(os.environ.get("AUTO_AUDIT_LOG", ""), "final",
                                  rule="final", verdict="auto_allow", cmd=cmd)
                elif _v == "N":
                    sys.stdout.write("%s%sauto 终审拒绝:%s%s\n"
                                     % (GREY, _SP, dim(_rs or "未给出理由", 0), ZERO))
                    _audit.record(os.environ.get("AUTO_AUDIT_LOG", ""), "final",
                                  rule="final", verdict="auto_deny", reason=_rs or "", cmd=cmd)
                    return "auto 终审拒绝(%s): %s" % (_rs or "no-reason", cmd)
                else:
                    # "无判定"必须自己解释清楚,否则用户只看到"被拒"却不知为何:
                    # 这一支是**终审器没回可用判定**(网络失败/输出不含 ALLOW|DENY),
                    # 安全上只能 fail-closed,但要把"为什么"说出来,并提示怎么继续。
                    sys.stdout.write("%s%sauto 终审不可用(终审器没回可用判定,按安全兜底拒绝):%s%s\n"
                                     % (GREY, _SP, dim(_rs or "无模型输出", 0), ZERO))
                    _audit.record(os.environ.get("AUTO_AUDIT_LOG", ""), "final",
                                  rule="final", verdict="auto_deny", reason="judge-unavailable", cmd=cmd)
                    return "auto 终审不可用(无判定),已拒(安全兜底): %s" % cmd
            else:
                _seam()._bump_auto()
        if not _auto and not _hd_approved:
            # 本会话已批过同一条命令 → 不再问、也不再花一次审批请求。
            # (硬墙走不到这里:_hd_approved 为真时上面已跳开;硬墙永远每次都要人 yes)
            _ck = _cmd_key(cmd)
            if _ck and _ck in _APPROVED_CMDS:
                sys.stdout.write("%s↺ 本会话已批准过同一命令,直接执行%s\n" % (GREY, ZERO))
                sys.stdout.flush()
                _audit.record(os.environ.get("AUTO_AUDIT_LOG", ""), "shell",
                              decision="allow", reason="session-approved", cmd=cmd)
                _av2 = "Y"
            else:
                _av2, _ars2 = _seam()._auth_think(cmd)
            if _av2 != "Y":
                # 命中提示:初审(_auth_think)之所以不放行(形如 "N2:外部写入"),正是
                # 本条命令需要人工确认的原因 —— 它就是给人看的"命中依据"(与硬墙/路径
                # 确认块同一个 `,命中: xxx` 形状)。没有理由时(初审拒绝但没给原因 / 初审
                # 异常判不出)也必须**明说兜底**,否则弹窗只剩一句"需要人工确认",用户
                # 根本不知道为啥要授权(用户实报)。
                from wchat_py.authparse import humanize_reason as _human_reason
                _auth_reason = _human_reason((_ars2 or "").strip())
                if not _auth_reason:
                    _auth_reason = ("初审未自动放行(未给出具体原因)" if _av2 == "N"
                                    else "初审不可用(安全兜底)")
                if _amode == "read":
                    from wchat_py.render import confirm_block as _confirm2
                    if not _confirm2("需要人工确认", mark=_auth_reason):
                        _audit.record(os.environ.get("AUTO_AUDIT_LOG", ""), "shell",
                                      decision="deny", reason="human-n", cmd=cmd)
                        return "用户未批准(转人工): %s" % cmd
                    _APPROVED_CMDS.add(_ck)
                    _note_path_grants(cmd, "rw")
                elif not _seam()._shell_approved(cmd, strict=False, reason=_auth_reason):
                    _audit.record(os.environ.get("AUTO_AUDIT_LOG", ""), "shell",
                                  decision="deny", reason="no-approval", cmd=cmd)
                    return ("用户未批准执行命令: %s\n(非 auto 档需人工确认;"
                            "当前无交互 tty 或未确认,已拒)" % cmd)
                else:
                    # 人批了 → 记账:同一条命令本会话不再问;它碰到的外部路径也记账
                    _APPROVED_CMDS.add(_ck)
                    _note_path_grants(cmd, "rw")
        from wchat_py import audit as _audit
        _audit.record(os.environ.get("AUTO_AUDIT_LOG", ""), "shell", decision="allow", cmd=cmd)
        _bg = a.get("run_in_background")
        if _bg is True or str(_bg).lower() == "true":
            # 真后台:stdin 断开 + 输出到日志 + 自成会话;登记进会话后台台账,
            # TUI 后台栏可见、可点 × 停止,wchat 退出时收掉(见 bgproc.py)。
            import subprocess as _sp
            import tempfile as _tf
            # 非 TUI(-st/run-st)也可能从这里起后台进程:先装退出清理处理器,和前台同款。
            try:
                from wchat_py.termpty import install_signal_cleanup
                try:
                    from wchat_py import mcp_boot as _mbc
                    install_signal_cleanup(extra=_mbc._atexit_stop)
                except Exception:
                    install_signal_cleanup()
            except Exception:
                pass
            _fd, _log = _tf.mkstemp(prefix="ct_bg_")
            os.close(_fd)
            with open(_log, "ab") as _lf:
                _p = _sp.Popen(["bash", "-c", cmd], stdin=_sp.DEVNULL,
                               stdout=_lf, stderr=_sp.STDOUT, start_new_session=True)
            try:
                from wchat_py import bgproc as _bgproc
                _bgproc.register(_p, cmd, _log)
            except Exception:
                pass
            _msg = ("✅ 服务已在后台启动:PID %d\n日志: %s\n"
                    "任务自然结束且你已空闲时,wchat 会自动发起一轮通知把退出码/耗时/日志路径告诉你;"
                    "**不要用 sleep / tail -f / 循环调用 background_processes 轮询等待**,"
                    "可以先结束本轮或继续做别的事。需要查看当前全部后台进程时再调用 background_processes。\n"
                    "停止服务: kill %d(若有残留子进程,先 pkill -P %d 再 kill %d);"
                    "也可在输入框上方后台栏点 × 停止"
                    % (_p.pid, _log, _p.pid, _p.pid, _p.pid))
            _status("后台启动 PID %s · 日志 %s" % (_p.pid, _log))
            return _msg
        from wchat_py.termpty import pty_run, install_signal_cleanup
        # 用户取消通道(TUI 的 Ctrl+C 只置这个标志,不产生 SIGINT)。
        # 拿不到就退化为 None = 行为与修复前一致,不会因此报错。
        try:
            from wchat_py import cancel as _cancel_mod
            _user_cancelled = _cancel_mod.cancelled
        except Exception:
            _user_cancelled = None
        # 跑命令前装上"被 kill 也要收掉前台进程组"的处理器(幂等)。
        # 为什么必须在这里装而不是启动时装:它的唯一职责是防前台命令变孤儿,
        # 没有前台命令时改变进程退出语义没有好处。MCP 的清理作为 extra 串进来,
        # 避免两套 handler 互相覆盖(谁后装谁生效)。
        try:
            from wchat_py import mcp_boot as _mbc
            install_signal_cleanup(extra=_mbc._atexit_stop)
        except Exception:
            install_signal_cleanup()
        # 单命令时长:**模型可自主指定**(`timeout` 参数),这是用户明确要的
        # "给 AI 自己控制上限的权力" —— 构建/跑全套测试/装依赖常常超过 120s,
        # 固定上限等于逼它把工作拆成做不到的碎片,或者干脆失败。
        #
        # 但"自主"不等于"无限":上限由 `CMD_TIMEOUT_MAX`(默认 3600s)兜底,
        # 否则一条手滑的 `timeout: 999999` 就能让 auto 会话挂一整天(无人值守时没人掐)。
        # 越界就**夹紧并说出来**:模型看到"实际按 3600s 执行"才知道自己该改。
        # 算法在 `_effective_timeout`(单一真源):横幅显示的那个秒数就是这里要用的,
        # 两处各算一遍必然分叉 —— 横幅写着 999999 而实际只跑 3600 就骗了用户。
        _timeout, _to_note = _effective_timeout(a)
        if _to_note:
            _status(_to_note, 0)
        _run_env = dict(os.environ,
                        GIT_PAGER="cat", PAGER="cat",
                        GIT_EDITOR="true", GIT_SEQUENCE_EDITOR="true",
                        GIT_TERMINAL_PROMPT="0")
        _disp, _full, _rc, _to, _intr = pty_run(
            ["bash", "-c", cmd], timeout=_timeout, win=int(os.environ.get("WIN", "10")),
            env=_run_env, should_cancel=_user_cancelled)
        # 输出按**窗口**上屏(多行):`pty_run` 的 `_disp` 就是 `WIN`(默认 10)行的尾部窗口,
        # 这是 master `run_with_window` 的原始行为,也是用户明确要保留的"流箱显示多行"。
        # 曾经改成"只显示首行" —— 那反而更差:看不到报错行在哪、`git status` 这类
        # 十几行的日常输出只剩一行,人得再让 AI 读一遍。**多行是要的,只是要灰、别刺眼。**
        # 完整输出仍然原样进上下文(下面 _trunc_for_context 之后 return)。
        from wchat_py.render import (BOX_PREFIX as _BP, STATUS_PREFIX as _SP,
                                     dim_after as _dim_after, think_full as _think_full)
        _n = len(_full.splitlines())
        # 展开与否**只看 `-tf`**(2026-12 用户明确要求:不要给同一件事两个开关)。
        # `-tf=off`(默认)→ 折叠成一行收尾;`-tf=on` → 多行展开。屏幕占用统一由一个
        # 档位决定,用户记一个就够了;`_full` 两档都原样回给模型。
        _expanded = _think_full()
        # 折叠档**没有箱子**,所以不收口(`└─ 完成 · 共 N 行`);展开档有 `│` 边框,
        # 才需要 `─┘` 闭合。两档混用会让折叠行看起来像"框被剪掉了"。
        _tail = " ─┘" if _expanded else ""
        if _expanded:
            for _ln in _disp:
                # 宽度按 `│ `(2 列)之后剩余算,行内不折 —— 折了会多出没有边框的续行,
                # 看上去像"输出错位"。
                sys.stdout.write("\033[2K\033[2m%s\033[0m%s\r\n"
                                 % (_BP, _dim_after(_BP, _ln)))
        if _to:
            # 超时提示必须给"下一步怎么办":光说"已终止"会逼模型猜它是不是该拆命令。
            _ts = _fmt_secs(_timeout)
            _, _max_to = _timeout_caps()
            sys.stdout.write("%s%s超过单命令上限 %ss,已终止 · 共 %d 行%s%s\n"
                             % (GREY, _SP, _ts, _n, _tail, ZERO))
            _full += ("\n(命令超过本次上限 %ss,已终止 · rc=%s。"
                      "若这条命令本来就该更久,请带上更大的 timeout 参数重试(上限 %ss);"
                      "需要一直活着的进程请改用 run_in_background=true。)"
                      % (_ts, _rc, _fmt_secs(_max_to)))
        elif _intr:
            sys.stdout.write("%s%s已中断 · 共 %d 行%s%s\n"
                             % (GREY, _SP, _n, _tail, ZERO))
        elif not _expanded:
            # 折叠档:**内容不上屏,只留收尾行**。`_full` 仍原样返回给模型,
            # 屏幕少几行不影响上下文。不再写"(屏幕显示最后 N 行)"—— 既然一行
            # 都没显示,那句话反而在骗人。
            sys.stdout.write("%s%s完成 · 共 %d 行%s%s\n" % (GREY, _SP, _n, _tail, ZERO))
        elif _n > len(_disp):
            # 只在**被窗口截短**时才说一句,否则纯属噪音(常态是 1-3 行)。
            sys.stdout.write("%s%s完成 · 共 %d 行(屏幕显示最后 %d 行)%s%s\n"
                             % (GREY, _SP, _n, len(_disp), _tail, ZERO))
        else:
            sys.stdout.write("%s%s完成 · 共 %d 行%s%s\n" % (GREY, _SP, _n, _tail, ZERO))
        sys.stdout.flush()
        # 进上下文前必须截断(master run_with_window → truncate_output)。
        # 两道闸:① 单行列宽(2000)② 行数(头尾各留)。
        # 少了第①道,`cat` 一个 minified 文件就等于把几十万字符塞进上下文,
        # 而且之后每次请求都重发一遍 —— 实测这一条就是 token 飞涨的主因。
        return _trunc_for_context(_full)
    # 走到这里说明:名字**在** tools_spec.json 里,但下面没有对应分支。
    # 这是**我们的实现缺口**(声明了却没接实现),不是模型的问题,
    # 所以要明说"请报告",而不是含糊地说一句"尚未迁移"。
    return ("错误:工具 %s 已在 schema 中声明,但缺少实现分支(这是 wchat 的内部缺陷,"
            "不是参数问题)。请改用其它工具完成这件事,并把这条信息告知用户。" % name)