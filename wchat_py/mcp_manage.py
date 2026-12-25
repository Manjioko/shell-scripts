#!/usr/bin/env python3
"""mcp_manage —— 模型可用的 MCP 清单管理工具(参照 `skill` 工具的正规入口)。

安全边界(比 skill 更严):

1. **默认只能预览**。`action=install` 的 `dry_run` 缺省 true,只校验并返回完整预览,
   不写任何文件;要落盘必须显式 `dry_run=false`。
2. **不做自动放行**。auto 档一律拒绝改动清单;非 auto 也必须通过 `confirm_block`
   的人工确认(严格确认),非交互环境拒绝。没有启动参数可以绕过人工确认。
3. **只改清单,不执行、不探测**。不启动 mcp server/daemon,不热加载;写入后只提示
   下次会话或用户手动 `wchat -mcp=<name>` 验证。这样模型不能借"安装"在当前会话里
   拉起任意命令或把假状态说成已连接。
4. **写盘复用 `mcp_cmd`**。字段校验、格式保持、`.bak` 备份、600 权限、原子写全部
   走同一份实现,避免两套逻辑漂移。
5. **`remove` 只删自己安装的**。安装成功写入 `~/.ct/mcp/installed.json` 台账
   (含条目指纹);`remove` 要求台账存在且当前清单条目指纹未变 —— 用户手写、随包
   seed、CLI 添加或被改过的条目一律拒绝,让用户自己 `wchat mcp remove`。
6. 每次实际写入/拒绝写审计(`kind=mcp_config`),不记录 env/header 值。
"""
from __future__ import annotations

import json
import os
import sys

from wchat_py import mcp_cmd as MC

ACTIONS = ("list", "install", "remove")
_QUOTA_USED = [0]
_REASON = [""]


def reset_quota():
    """测试/换会话用:清空本会话安装计数。"""
    _QUOTA_USED[0] = 0


def _quota():
    try:
        v = int(os.environ.get("AUTO_MAX_MCP_INSTALLS") or 5)
        return v if v > 0 else 5
    except (TypeError, ValueError):
        return 5


def _audit(verdict, action="", **fields):
    try:
        from wchat_py import audit as _au
        _au.record(os.environ.get("AUTO_AUDIT_LOG", ""), "mcp_config",
                   rule="MCP_CONFIG", action=action, verdict=verdict, **fields)
    except Exception:
        pass


def _in_auto():
    mode = (os.environ.get("AUTO_MODE") or os.environ.get("WCHAT_AUTO_MODE") or "").strip().lower()
    if mode in ("read", "sandbox", "full"):
        return True
    return os.environ.get("WCHAT_AUTO_ASSUME_YES") == "1"


def _as_bool(v, default=True):
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() not in ("false", "0", "no", "off", "")


def _confirm_available():
    try:
        from wchat_py import render as _r
        if _r._CONFIRM_HOOK[0] is not None:
            return True
    except Exception:
        pass
    return sys.stdin.isatty()


def _ask_human(title, text, ask, mark=""):
    """把预览摊给用户并严格确认(必须逐字 yes)。返回是否批准;原因写入 `_REASON`。

    `mark`: 弹窗/确认块里的命中摘要(TUI 弹窗会盖住 stdout 预览,不能只靠"见上")。
    """
    sys.stdout.write(text.rstrip("\n") + "\n")
    sys.stdout.flush()
    _hook = None
    try:
        from wchat_py import render as _r
        _hook = _r._CONFIRM_HOOK[0]
    except Exception:
        _hook = None
    if _hook is None and not sys.stdin.isatty():
        _REASON[0] = "no_tty"
        return False
    from wchat_py.render import confirm_block
    ok = confirm_block(title, strict=True, ask=ask, mark=mark)
    _REASON[0] = "human_yes" if ok else "human_no"
    return ok


def _pairs_from_args(a):
    """把工具参数收敛成 [(name, entry)];非法抛 ValueError。"""
    raw_json = a.get("json")
    structured = ("url", "command", "args", "env", "headers",
                  "description", "allowed_tools")
    if raw_json is not None and (not isinstance(raw_json, str) or raw_json.strip()):
        if any(a.get(k) not in (None, "", [], {}) for k in structured):
            raise ValueError("json 与结构化字段(url/command/args/env/headers/description/allowed_tools)不要混用")
        raw = raw_json if isinstance(raw_json, str) else json.dumps(raw_json, ensure_ascii=False)
        try:
            return MC._entries_from_json(raw, str(a.get("name") or "").strip())
        except ValueError as e:
            raise ValueError(str(e))

    name = str(a.get("name") or "").strip()
    if not name:
        raise ValueError("install 需要 name(server 名)")
    url = str(a.get("url") or "").strip()
    command = str(a.get("command") or "").strip()
    if url and command:
        raise ValueError("url 与 command 只能二选一(一个 server 要么远端要么本地命令)")
    if not url and not command:
        raise ValueError("install 需要 url 或 command 之一")

    args_v = a.get("args")
    if args_v is None:
        args_list = []
    elif isinstance(args_v, list):
        args_list = [str(x) for x in args_v]
    elif isinstance(args_v, str):
        raise ValueError("args 必须是字符串数组,例如 [\"-y\", \"some-mcp\"]")
    else:
        raise ValueError("args 必须是字符串数组")

    def _kv(field):
        v = a.get(field)
        if v is None:
            return {}
        if not isinstance(v, dict):
            raise ValueError("%s 必须是字符串键值对象" % field)
        out = {}
        for k, val in v.items():
            if not isinstance(k, str) or not isinstance(val, str):
                raise ValueError("%s 的键和值都必须是字符串" % field)
            out[k] = val
        return out

    env_v = _kv("env")
    headers_v = _kv("headers")
    allowed = a.get("allowed_tools")
    if allowed is None:
        allowed_list = []
    elif isinstance(allowed, list):
        allowed_list = [str(x) for x in allowed]
    elif isinstance(allowed, str):
        allowed_list = [x.strip() for x in allowed.split(",") if x.strip()]
    else:
        raise ValueError("allowed_tools 必须是字符串数组")

    entry = MC.build_entry(
        "http" if url else "stdio", url=url, command=command,
        args=args_list, env=env_v, headers=headers_v,
        description=str(a.get("description") or "").strip(),
        allowed=allowed_list)
    return [(name, entry)]


def _entry_summary(entry):
    if not isinstance(entry, dict):
        return "(条目不是对象)"
    if entry.get("command"):
        s = "stdio · %s" % entry.get("command")
        if isinstance(entry.get("args"), list) and entry.get("args"):
            s += " " + " ".join(str(x) for x in entry["args"])
    elif entry.get("baseUrl") or entry.get("url"):
        s = "http · %s" % (entry.get("baseUrl") or entry.get("url"))
    else:
        s = "(无 command/url)"
    s = " ".join(str(s).split())
    if len(s) > 160:
        s = s[:159] + "…"
    desc = str(entry.get("description") or "").strip()
    if desc:
        desc = " ".join(desc.split())
        s += " · 说明: %s" % (desc[:80] + ("…" if len(desc) > 80 else ""))
    return s


def _do_list():
    path = MC._config_path()
    try:
        data = MC._load(path)
    except ValueError as e:
        return "错误: MCP 清单读不了(%s): %s" % (path, e)
    servers = data.get("mcpServers") or {}
    if not isinstance(servers, dict):
        return "错误: MCP 清单里的 mcpServers 不是对象: %s" % path
    ledger = MC.ledger_read().get("servers") or {}
    out = ["MCP 清单: %s" % path]
    if not servers:
        out.append("(没有任何 server;可用 action=install 添加;先 dry_run 预览)")
    else:
        out.append("已声明的 server(%d):" % len(servers))
        for name, entry in servers.items():
            if not isinstance(entry, dict):
                out.append("- %s · (条目不是对象)" % name)
                continue
            led = ledger.get(name)
            if led and led.get("entry_sha256") == MC.entry_digest(entry):
                prov = "mcp_manage 安装"
            elif led:
                prov = "mcp_manage 曾安装,之后被修改(不归模型删)"
            else:
                prov = "用户/seed/CLI 管理"
            out.append("- %s · %s · %s" % (name, _entry_summary(entry), prov))
    out.append("本工具只管理清单,不热加载/不探测;查看运行态/健康用 mcp_admin;"
               "安装/移除后重开会话生效。")
    return "\n".join(out)


def _kind_of(entry):
    return "http" if isinstance(entry, dict) and entry.get("baseUrl") else "stdio"


def _do_install(a):
    try:
        pairs = _pairs_from_args(a)
    except ValueError as e:
        _audit("rejected", action="install", reason="invalid_args")
        return "错误: %s" % e
    try:
        path, data, preview = MC.prepare_add(pairs, MC._config_path())
    except ValueError as e:
        _audit("rejected", action="install", reason="validate_failed")
        return "错误: %s" % e

    names = [n for n, _ in pairs]
    kinds = [_kind_of(e) for _, e in pairs]
    dry = _as_bool(a.get("dry_run"), True)
    if dry:
        return (preview.strip("\n") +
                "\n▶ 以上为预览,**未写入**。请把这段原样转述给用户并请他确认;"
                "得到明确同意后再用相同参数传 dry_run=false 安装。\n"
                "说明:这些 command/args 以后可能由 mcporter daemon 自动启动;"
                "env/header 只允许 ${VAR} 占位,明文密钥会被拒绝。")

    if _in_auto():
        _audit("auto_deny", action="install", names=names, kinds=kinds, reason="auto_mode")
        return ("错误:[MCP_MANAGE] auto 模式下不允许模型自助安装 MCP。\n"
                "请退出 auto 后由用户确认,或让用户自己运行 wchat mcp add。")
    if not _confirm_available():
        _audit("no_tty", action="install", names=names, kinds=kinds)
        return ("错误:[MCP_MANAGE] 当前没有可确认的人(非交互环境),不执行安装。\n"
                "请让用户在交互终端确认,或用户自己运行 wchat mcp add。")
    if _QUOTA_USED[0] >= _quota():
        _audit("quota", action="install", names=names, kinds=kinds, used=_QUOTA_USED[0])
        return ("错误:[MCP_MANAGE] 本会话 MCP 安装次数已达上限(%d 次,AUTO_MAX_MCP_INSTALLS)。"
                % _quota())

    _REASON[0] = ""
    if len(pairs) == 1:
        _mark = "server「%s」 · %s" % (pairs[0][0], " ".join(_entry_summary(pairs[0][1]).split())[:120])
    else:
        _mark = "server「%s」 · 共 %d 个" % ("、".join(names), len(pairs))
    ok = _ask_human("安装 MCP server(将写入清单)", preview.strip("\n"),
                    ask="是否安装", mark=_mark)
    if not ok:
        why = _REASON[0] or "human_no"
        _audit(why, action="install", names=names, kinds=kinds)
        if why == "no_tty":
            return "错误:[MCP_MANAGE] 当前没有可确认的人(非交互环境),不执行安装。"
        return "已取消安装 MCP(未改动任何文件)。"

    before = MC.read_raw(path)
    okw, err, bak = MC.commit_config(path, data)
    if not okw:
        _audit("failed", action="install", names=names, kinds=kinds, reason="write_failed")
        return "错误: 写入 MCP 清单失败: %s" % err
    if not MC.ledger_record(pairs):
        MC.restore_raw(path, before)
        _audit("failed", action="install", names=names, kinds=kinds, reason="ledger_failed")
        return "错误: 安装台账写入失败,已回滚 MCP 清单,未改动任何 server。"
    try:
        from wchat_py import mcp_boot
        mcp_boot.mark_enabled()
    except Exception:
        pass
    _QUOTA_USED[0] += 1
    _audit("human_yes", action="install", names=names, kinds=kinds, backup=bool(bak))
    return ("✅ 已写入 MCP 清单: %s\n"
            "   server: %s\n"
            "   备份: %s\n"
            "   本会话不会热加载或自动探测;请退出后重开 wchat,或由用户运行 "
            "`wchat -mcp=<server名>` 验证。\n"
            "   ⚠ 已配置的 command 会在后续会话由 daemon 启动,请确认来源可信。"
            % (path, ", ".join(names), bak or "(无原文件备份)"))


def _do_remove(a):
    name = str(a.get("name") or "").strip()
    if not name:
        return "错误:remove 需要 name(要移除的 server 名)。先用 action=list 看清单。"
    try:
        path, data, old = MC.prepare_remove(name, MC._config_path())
    except ValueError as e:
        _audit("rejected", action="remove", name=name)
        return "错误: %s" % e
    led = MC.ledger_get(name)
    if not led:
        _audit("denied", action="remove", name=name, reason="not_tool_installed")
        return ("✗ 拒绝移除 %s:它不是通过 mcp_manage 安装的(用户手写/seed/CLI 添加的"
                "条目归用户管理)。\n  请用户自己执行: wchat mcp remove %s" % (name, name))
    if led.get("entry_sha256") != MC.entry_digest(old):
        _audit("denied", action="remove", name=name, reason="modified_after_install")
        return ("✗ 拒绝移除 %s:清单里的条目在安装后已被修改(与安装台账指纹不一致),"
                "不归模型删除。\n  请用户自己确认后执行: wchat mcp remove %s" % (name, name))
    if _in_auto():
        _audit("auto_deny", action="remove", name=name, reason="auto_mode")
        return ("错误:[MCP_MANAGE] auto 模式下不允许模型移除 MCP。\n"
                "请退出 auto 后由用户确认,或让用户自己运行 wchat mcp remove %s。" % name)
    if not _confirm_available():
        _audit("no_tty", action="remove", name=name)
        return ("错误:[MCP_MANAGE] 当前没有可确认的人(非交互环境),不执行移除。\n"
                "请让用户在交互终端确认,或用户自己运行 wchat mcp remove %s。" % name)

    preview = MC.preview_text(name, old, path, verb="从清单移除")
    _REASON[0] = ""
    ok = _ask_human("移除 MCP server(将写回清单)", preview.strip("\n"),
                    ask="是否删除", mark="server「%s」" % name)
    if not ok:
        why = _REASON[0] or "human_no"
        _audit(why, action="remove", name=name)
        if why == "no_tty":
            return "错误:[MCP_MANAGE] 当前没有可确认的人(非交互环境),不执行移除。"
        return "已取消移除 MCP server %s,未改动任何文件。" % name

    okw, err, bak = MC.commit_config(path, data)
    if not okw:
        _audit("failed", action="remove", name=name, reason="write_failed")
        return "错误: 移除失败: %s" % err
    led_ok = MC.ledger_forget(name)
    _audit("human_yes", action="remove", name=name, backup=bool(bak))
    msg = ("✅ 已从 MCP 清单移除 %s\n"
           "   备份: %s\n"
           "   本会话不会热卸载/热加载;重开会话后生效。\n"
           "   恢复: 由用户从备份 %s 或重新 wchat mcp add。"
           % (name, bak or "(无原文件备份)", bak or "(无)"))
    if not led_ok:
        msg += "\n   ⚠ 安装台账清理失败(清单已移除):请用户检查 %s" % MC._ledger_path()
    return msg


def run(args):
    """`mcp_manage` 工具实现。返回给模型的文本(不 print 最终结果)。"""
    a = args if isinstance(args, dict) else {}
    action = str(a.get("action") or "list").strip().lower()
    if action not in ACTIONS:
        return ("错误:action 必须是 %s 之一(收到 %r)。\n"
                "  · list —— 看 MCP 清单(不热加载/不探测)\n"
                "  · install —— 默认 dry_run=true 只预览;确认后 dry_run=false 写清单\n"
                "  · remove —— 只允许移除通过 mcp_manage 安装且未被改动的 server"
                % ("/".join(ACTIONS), action or "(空)"))
    if action == "list":
        return _do_list()
    if action == "install":
        return _do_install(a)
    return _do_remove(a)


if __name__ == "__main__":
    sys.stdout.write(run(json.loads(sys.argv[1] if len(sys.argv) > 1 else "{}")) + "\n")
