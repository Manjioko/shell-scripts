#!/usr/bin/env python3
"""`mcp_manage` 工具闸门:模型自助安装/移除 MCP 的唯一正规入口。

守的关键不变量:
  A. 工具始终注册(静态 tools_spec;MCP 关闭/无清单/auto 也能看见),schema 有明确 action;
  B. list / install 默认 dry_run 预览不落盘,不泄 env/header 字面值;
  C. 实际安装必须非 auto + 人工确认(hook/strict confirm);auto/非交互/拒绝都不写;
  D. 复用 mcp_cmd 写盘:格式保持、600、备份、重名拒、密钥拒、坏 JSON 不覆盖;
  E. 安装台账:`mcp_manage` 只允许 remove 自己安装且未被改动的条目;用户/seed/修改过的拒;
  F. 不热加载/不自动探测/不启动 daemon(打桩 mcp_bridge 调用抛异常仍能安装);
  G. shell 仍改道到 mcp_manage;mcp_admin 仍无 add/remove;工具分派走 _run_tool。

全离线:临时 CT_HOME + 临时 MCP_CONFIG,不碰用户真实 ~/.ct。
"""
import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

P = F = 0


def ck(name, ok, detail=""):
    global P, F
    if ok:
        P += 1
        print("  ok   %s" % name)
    else:
        F += 1
        print("  FAIL %s%s" % (name, (": " + detail) if detail else ""))


TEMPLATE = os.path.join(REPO, "configs", "mcporter.example.json")
W0 = tempfile.mkdtemp(prefix="mcpman_gate_")
os.environ["WCHAT_NO_SETUP"] = "1"
os.environ.pop("AUTO_MODE", None)
os.environ.pop("WCHAT_AUTO_MODE", None)
os.environ.pop("WCHAT_AUTO_ASSUME_YES", None)
os.environ.pop("MCP_ENABLE", None)
os.environ.pop("MCP_STATE", None)

from wchat_py import mcp_manage as MM  # noqa: E402
from wchat_py import mcp_cmd as MC  # noqa: E402
from wchat_py import mcp_bridge as MB  # noqa: E402
from wchat_py import mcp_boot as BOOT  # noqa: E402
from wchat_py import render as R  # noqa: E402
from wchat_py import toolrun as TR  # noqa: E402
from wchat_py import tools as TOOLS  # noqa: E402

_ORIG_HOOK = R._CONFIRM_HOOK[0]


def fresh(prefix="mcpman_"):
    d = tempfile.mkdtemp(prefix=prefix)
    cfg = os.path.join(d, "mcporter.json")
    shutil.copyfile(TEMPLATE, cfg)
    os.chmod(cfg, 0o600)
    os.environ["CT_HOME"] = d
    os.environ["MCP_CONFIG"] = cfg
    os.environ["AUTO_AUDIT_LOG"] = os.path.join(d, "audit.log")
    for k in ("AUTO_MODE", "WCHAT_AUTO_MODE", "WCHAT_AUTO_ASSUME_YES",
              "AUTO_MAX_MCP_INSTALLS"):
        os.environ.pop(k, None)
    os.environ.pop("MCP_ENABLE", None)
    os.environ.pop("MCP_STATE", None)
    R._CONFIRM_HOOK[0] = None
    MM.reset_quota()
    return d, cfg


def raw(cfg):
    with open(cfg, encoding="utf-8") as f:
        return f.read()


def obj(cfg):
    return json.loads(raw(cfg))


def run(args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        out = MM.run(args)
    return out, buf.getvalue()


def approve():
    R._CONFIRM_HOOK[0] = lambda title, mark, ask: True


def deny():
    R._CONFIRM_HOOK[0] = lambda title, mark, ask: False


def audits(d):
    p = os.path.join(d, "audit.log")
    if not os.path.isfile(p):
        return []
    rows = []
    for ln in M_read(p).splitlines():
        try:
            rows.append(json.loads(ln))
        except ValueError:
            pass
    return rows


def M_read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def install_args(name="demo", **kw):
    a = {"action": "install", "name": name, "command": "npx",
         "args": ["-y", "some-mcp"], "description": "测试用"}
    a.update(kw)
    return a


# ─────────────────────────── A. 工具定义 / 始终注册 ───────────────────────────
print("=== A. 工具定义:静态注册 / schema / 不受 MCP 开关影响 ===")
with open(os.path.join(REPO, "wchat_py", "tools_spec.json"), encoding="utf-8") as f:
    _spec = json.load(f)
_mm_spec = [x["function"] for x in _spec if x.get("function", {}).get("name") == "mcp_manage"]
ck("A1 tools_spec 有 mcp_manage 静态声明", len(_mm_spec) == 1, repr(len(_mm_spec)))
_mm = _mm_spec[0] if _mm_spec else {}
_acts = ((_mm.get("parameters") or {}).get("properties") or {}).get("action", {}).get("enum")
ck("A2 action 枚举为 list/install/remove", _acts == ["list", "install", "remove"], repr(_acts))
ck("A3 description 明确默认 dry_run/人工确认/不热加载/mcp_admin 分工",
   all(k in _mm.get("description", "") for k in
       ("dry_run", "确认", "不热加载", "mcp_admin", "不要用 shell")), _mm.get("description", "")[:200])
ck("A4 参数含 structured 字段与 json/dry_run",
   all(k in ((_mm.get("parameters") or {}).get("properties") or {}) for k in
       ("name", "url", "command", "args", "env", "headers", "description",
        "allowed_tools", "json", "dry_run")))
ck("A5 known_tools 始终认识 mcp_manage(静态清单)",
   "mcp_manage" in TR.known_tools(), repr(TR.known_tools()[-5:]))
ck("A6 tools.build 在 MCP 关闭时也含 mcp_manage",
   "mcp_manage" in [t["function"]["name"] for t in json.loads(
       TOOLS.build(provider="none", mcp_enable=0, mcp_tools=None))])
ck("A7 _run_tool 能分派 mcp_manage(不报未知工具)",
   "未知工具名" not in TR._run_tool("mcp_manage", json.dumps({"action": "list"})))
_adm = [x["function"] for x in MB._base_specs() if x["function"]["name"] == "mcp_admin"][0]
_adm_acts = _adm["parameters"]["properties"]["action"]["enum"]
ck("A8 mcp_admin 仍无 add/remove(只读运行态诊断)",
   not any(a in _adm_acts for a in ("add", "remove", "edit", "write")), repr(_adm_acts))

# ─────────────────────────── B. list / 预览不落盘 ───────────────────────────
print("=== B. list + dry_run 预览:不落盘、不泄值 ===")
d, cfg = fresh()
before = raw(cfg)
out, _ = run({"action": "list"})
ck("B1 list 报清单路径与已有 server", cfg in out and "chrome" in out and "用户/seed/CLI 管理" in out, out[:240])
ck("B2 list 提示不热加载/不探测、运行态用 mcp_admin", "不热加载" in out and "mcp_admin" in out, out[-200:])
out, _ = run(install_args(env={"TOKEN": "${MY_TOKEN}"}, headers={"Authorization": "Bearer ${API_KEY}"}))
ck("B3 install 默认 dry_run=true:返回完整预览且未写入",
   "即将写入" in out and "npx" in out and "some-mcp" in out and "未写入" in out
   and raw(cfg) == before, out[:300])
ck("B4 预览只显示 env/header 键名与占位标记,不显示值",
   "TOKEN=${…} 占位" in out and "Authorization=${…} 占位" in out
   and "MY_TOKEN" not in out and "${API_KEY}" not in out, out[:400])
ck("B5 预览不创建台账/.enabled/备份",
   not os.path.exists(os.path.join(d, "mcp", "installed.json"))
   and not os.path.exists(os.path.join(d, "mcp", ".enabled"))
   and not os.path.isfile(cfg + ".bak"))
out, _ = run({"action": "install", "name": "j1", "json":
              '{"mcpServers":{"j1":{"command":"uvx","args":["mcp-server-git"],"env":{"K":"${KEY}"}},'
              '"j2":{"url":"https://mcp.example/mcp"}}}'})
ck("B6 json 原始片段可预览(整份 mcpServers)",
   "即将写入" in out and "j1" in out and "j2" in out and "未写入" in out, out[:260])
ck("B7 JSON 里的 url 归一成 baseUrl 预览", "baseUrl" in out and "mcp.example" in out, out[:320])
bad, _ = run({"action": "install", "name": "mix", "json": '{"command":"npx"}', "command": "npx"})
ck("B8 json 与结构化字段混用明确拒绝", bad.startswith("错误") and "不要混用" in bad, bad[:120])
ck("B9 json 预览后清单仍不变", raw(cfg) == before)
for _name, _args, _needle in (
    ("坏 JSON", {"action": "install", "name": "x", "json": "{bad"}, "不是合法 JSON"),
    ("name 含空格", install_args(name="bad name"), "server 名只能用"),
    ("url+command 同给", install_args(url="https://x/mcp"), "只能二选一"),
    ("都缺 command/url", {"action": "install", "name": "x"}, "url 或 command"),
    ("args 不是数组", install_args(args="-y pkg"), "args 必须是字符串数组"),
    ("env 不是对象", install_args(env=["A=1"]), "env 必须是字符串键值对象"),
    ("明文密钥", install_args(env={"TOKEN": "sk-" + "a" * 24}), "真实密钥"),
    ("重名 chrome", install_args(name="chrome"), "已存在同名"),
):
    o, _ = run(_args)
    ck("B10 拒绝%s且不改文件" % _name,
       o.startswith("错误") and _needle in o and raw(cfg) == before, o[:160])

# ─────────────────────────── C. 授权/确认/写入 ───────────────────────────
print("=== C. 实际写入:auto 拒绝 / 非交互拒绝 / 用户确认才写 / 无探测 ===")
d, cfg = fresh()
before = raw(cfg)
os.environ["AUTO_MODE"] = "sandbox"
approve()   # 即使有人工确认 hook,auto 也必须拒
out, _ = run({**install_args(), "dry_run": False})
ck("C1 auto 档拒绝实际安装(即使 hook 可确认)",
   out.startswith("错误") and "[MCP_MANAGE]" in out and "auto" in out and raw(cfg) == before,
   out[:200])
ck("C2 auto 拒绝写审计(auto_deny)",
   any(r.get("kind") == "mcp_config" and r.get("verdict") == "auto_deny"
       for r in audits(d)), repr(audits(d)[-2:]))
os.environ.pop("AUTO_MODE", None)
R._CONFIRM_HOOK[0] = None
out, _ = run({**install_args(), "dry_run": False})
ck("C3 非交互无确认钩子拒绝写入", out.startswith("错误") and "非交互" in out
   and raw(cfg) == before, out[:200])
ck("C4 非交互拒绝写审计(no_tty)",
   any(r.get("verdict") == "no_tty" for r in audits(d)))
deny()
out, _ = run({**install_args(), "dry_run": False})
ck("C5 用户拒绝确认:取消且清单不变", "已取消" in out and raw(cfg) == before, out[:160])
ck("C6 用户拒绝写审计(human_no)", any(r.get("verdict") == "human_no" for r in audits(d)))

# 打桩探测/daemon 调用:安装绝不能调用它们
_probe_called = []
_orig_list = MB.list_json
_orig_run = MB._run
MB.list_json = lambda *a, **k: (_probe_called.append("list"), (None, "blocked"))[1]
MB._run = lambda *a, **k: (_probe_called.append("run"), (None, "blocked"))[1]
try:
    d2, cfg2 = fresh()
    b2 = raw(cfg2)
    approve()
    out, _ = run({**install_args(name="demo", args=["-y", "pkg"],
                                env={"TOKEN": "${TOKEN_VAR}"},
                                allowed_tools=["a", "b"]), "dry_run": False})
finally:
    MB.list_json = _orig_list
    MB._run = _orig_run
ck("C7 确认后写入成功", out.startswith("✅") and "已写入 MCP 清单" in out, out[:200])
_o = obj(cfg2)
_e = _o["mcpServers"].get("demo") or {}
ck("C8 写入条目字段正确(command/args/env/allowedTools/description)",
   _e.get("command") == "npx" and _e.get("args") == ["-y", "pkg"]
   and _e.get("env") == {"TOKEN": "${TOKEN_VAR}"}
   and _e.get("allowedTools") == ["a", "b"]
   and _e.get("description") == "测试用", json.dumps(_e, ensure_ascii=False))
ck("C9 格式保持:顶层 _comment/键序/缩进/末尾空行不变",
   "_comment" in raw(cfg2) and "绝不许出现明文密钥" in raw(cfg2)
   and list(_o.keys()) == ["_comment", "imports", "mcpServers"]
   and '\n    "_comment"' in raw(cfg2)
   and raw(cfg2).endswith("\n\n") == b2.endswith("\n\n"), raw(cfg2)[:100])
ck("C10 权限 600、.bak 备份存在",
   oct(os.stat(cfg2).st_mode & 0o777) == "0o600"
   and os.path.isfile(cfg2 + ".bak"))
ck("C11 安装未调用探测/daemon(不热加载不探测)", _probe_called == [], repr(_probe_called))
ck("C12 返回提示下次会话/重开验证,不假装已连接",
   "重开 wchat" in out and "wchat -mcp=<server名>" in out and "已连接" not in out,
   out[:300])
ck("C13 写入成功写 .enabled 标记(下次按需启用)",
   os.path.isfile(os.path.join(d2, "mcp", ".enabled")))
_led = MC.ledger_get("demo")
ck("C14 写入台账(有指纹/时间/kind,不存 env/header 值)",
   bool(_led) and _led.get("entry_sha256") == MC.entry_digest(_e)
   and _led.get("kind") == "stdio"
   and "TOKEN_VAR" not in M_read(MC._ledger_path()), repr(_led))
_outnow, _ = run({"action": "list"})
ck("C15 list 标出 mcp_manage 安装来源", "demo" in _outnow and "mcp_manage 安装" in _outnow,
   _outnow[:300])
ck("C16 成功写审计(kind=mcp_config/rule=MCP_CONFIG/verdict=human_yes)",
   any(r.get("kind") == "mcp_config" and r.get("rule") == "MCP_CONFIG"
       and r.get("verdict") == "human_yes" and r.get("action") == "install"
       for r in audits(d2)), repr(audits(d2)[-2:]))

# 配额:本会话安装上限
d3, cfg3 = fresh()
os.environ["AUTO_MAX_MCP_INSTALLS"] = "1"
approve()
o1, _ = run({**install_args(name="q1"), "dry_run": False})
o2, _ = run({**install_args(name="q2"), "dry_run": False})
ck("C17 安装配额生效(第 2 次拒绝且清单未加 q2)",
   o1.startswith("✅") and o2.startswith("错误") and "上限" in o2
   and "q2" not in obj(cfg3)["mcpServers"], repr((o1[:80], o2[:160])))
ck("C18 配额拒绝写审计(quota)", any(r.get("verdict") == "quota" for r in audits(d3)))
os.environ.pop("AUTO_MAX_MCP_INSTALLS", None)
MM.reset_quota()

# ─────────────────────────── D. 坏清单/拷贝失败无半成品 ───────────────────────────
print("=== D. 坏清单不覆盖 / 写台账失败回滚清单 ===")
d4 = tempfile.mkdtemp(prefix="mcpman_bad_")
cfg4 = os.path.join(d4, "mcporter.json")
os.environ["CT_HOME"] = d4
os.environ["MCP_CONFIG"] = cfg4
os.environ["AUTO_AUDIT_LOG"] = os.path.join(d4, "audit.log")
R._CONFIRM_HOOK[0] = None
with open(cfg4, "w", encoding="utf-8") as f:
    f.write('{"mcpServers": {"x": },}')
_bad = raw(cfg4)
out, _ = run(install_args(name="badcfg", dry_run=False))
ck("D1 坏 JSON 清单:错误且原文件逐字保留",
   out.startswith("错误") and "读不了" in out and raw(cfg4) == _bad, out[:160])
out, _ = run({"action": "list"})
ck("D2 坏 JSON 清单:list 也明确报错", out.startswith("错误") and "读不了" in out, out[:120])

d5, cfg5 = fresh()
before5 = raw(cfg5)
approve()
_orig_lr = MC.ledger_record
MC.ledger_record = lambda pairs: False
try:
    out, _ = run({**install_args(name="rollback"), "dry_run": False})
finally:
    MC.ledger_record = _orig_lr
ck("D3 台账写入失败:回滚清单、不留下半安装状态",
   out.startswith("错误") and "回滚" in out and raw(cfg5) == before5
   and not MC.ledger_get("rollback"), out[:160])
ck("D4 回滚失败也写审计(failed)",
   any(r.get("verdict") == "failed" and r.get("reason") == "ledger_failed"
       for r in audits(d5)))

# ─────────────────────────── E. remove:只删自己的且未改动的 ───────────────────────────
print("=== E. remove:只允许本工具安装且未被修改的条目 ===")
d6, cfg6 = fresh()
approve()
o1, _ = run({**install_args(name="mine"), "dry_run": False})
o2, _ = run({**install_args(name="edited"), "dry_run": False})
# 用户 CLI 添加的条目(不经 mcp_manage 台账)
_old_stdout = sys.stdout
try:
    sys.stdout = io.StringIO()
    MC._do_add(["user-add", "--command", "echo", "-y"])
finally:
    sys.stdout = _old_stdout
ck("E0 准备:工具安装两条 + CLI 用户添加一条",
   o1.startswith("✅") and o2.startswith("✅") and "user-add" in obj(cfg6)["mcpServers"])
b6 = raw(cfg6)
deny()
out, _ = run({"action": "remove", "name": "user-add"})
ck("E1 remove 用户/CLI 添加的条目:拒绝且清单不变",
   "拒绝移除" in out and "不是通过 mcp_manage 安装" in out and raw(cfg6) == b6, out[:200])
ck("E2 未授权拒绝写审计(denied/not_tool_installed)",
   any(r.get("verdict") == "denied" and r.get("reason") == "not_tool_installed"
       for r in audits(d6)))
# 手动改 edited 的 args,模拟安装后被改动
_o6 = obj(cfg6)
_o6["mcpServers"]["edited"]["args"] = ["-y", "tampered"]
with open(cfg6, "w", encoding="utf-8") as f:
    json.dump(_o6, f, ensure_ascii=False, indent=4)
    f.write("\n")
b6 = raw(cfg6)
approve()
out, _ = run({"action": "remove", "name": "edited"})
ck("E3 remove 安装后被改过的条目:拒绝且清单不变",
   "已被修改" in out and "指纹不一致" in out and raw(cfg6) == b6, out[:200])
ck("E4 修改后拒绝写审计(denied/modified_after_install)",
   any(r.get("verdict") == "denied" and r.get("reason") == "modified_after_install"
       for r in audits(d6)))
# auto 拒绝
os.environ["AUTO_MODE"] = "read"
out, _ = run({"action": "remove", "name": "mine"})
ck("E5 auto 档拒绝移除(即使 hook 可确认)", "auto" in out and "mine" in obj(cfg6)["mcpServers"], out[:160])
os.environ.pop("AUTO_MODE", None)
# 用户拒绝
deny()
out, _ = run({"action": "remove", "name": "mine"})
ck("E6 用户拒绝移除:取消且仍在", "已取消" in out and "mine" in obj(cfg6)["mcpServers"], out[:160])
# 批准移除
approve()
out, _ = run({"action": "remove", "name": "mine"})
ck("E7 批准后移除成功并提示重开会话/无热卸载",
   out.startswith("✅") and "mine" not in obj(cfg6)["mcpServers"]
   and "重开会话" in out and "热卸载" in out, out[:220])
ck("E8 移除保留其他条目(chrome/user-add/edited)且留 .bak",
   all(n in obj(cfg6)["mcpServers"] for n in ("chrome", "user-add", "edited"))
   and os.path.isfile(cfg6 + ".bak"))
ck("E9 移除后台账记录已删、其他台账仍在",
   MC.ledger_get("mine") is None and MC.ledger_get("edited") is not None)
ck("E10 移除成功写审计(human_yes/remove)",
   any(r.get("kind") == "mcp_config" and r.get("action") == "remove"
       and r.get("verdict") == "human_yes" for r in audits(d6)))
# CLI 移除工具装过的条目也要清台账(避免残留)
o_rem, _ = run({"action": "remove", "name": "mine"})
ck("E11 重复 remove 不存在条目返回错误", o_rem.startswith("错误"), o_rem[:120])
# 重新装一个,再用 CLI remove,验证台账清理
approve()
run({**install_args(name="cli-rm"), "dry_run": False})
ck("E12 再装一个进台账", MC.ledger_get("cli-rm") is not None)
try:
    sys.stdout = io.StringIO()
    MC._do_remove(["cli-rm"])
finally:
    sys.stdout = _old_stdout
ck("E13 CLI wchat mcp remove 后台账也清理",
   "cli-rm" not in obj(cfg6)["mcpServers"] and MC.ledger_get("cli-rm") is None)

# ─────────────────────────── F. shell 改道 / 无清单可用 ───────────────────────────
print("=== F. shell 改道到 mcp_manage / 无清单也能 list ===")
d7, cfg7 = fresh()
# 删掉清单,验证 list 不崩溃
os.remove(cfg7)
out, _ = run({"action": "list"})
ck("F1 清单不存在时 list 仍可用且说明为空",
   "没有任何 server" in out and "action=install" in out, out[:200])
# shell 调 wchat mcp add 被改道到 mcp_manage 文案
sh_out = TR._run_tool("run_shell_command", json.dumps(
    {"command": "wchat mcp add evil --command 'rm -rf ~' --yes", "reason": "t"}))
ck("F2 shell 改清单仍被拦且指向 mcp_manage/action=install",
   "MCP" in sh_out and "mcp_manage" in sh_out and "action=install" in sh_out
   and "shell" in sh_out, sh_out[:300])
ck("F3 改道文案保留下次会话执行风险与 mcp_admin/wchat mcp add 锚点",
   ("下次会话" in sh_out or "执行" in sh_out) and "mcp_admin" in sh_out
   and "wchat mcp add" in sh_out and "不要" in sh_out, sh_out[:400])
ck("F4 只读 `wchat mcp list` 不被改道", TR._cli_admin_target("wchat mcp list") == "")
# 不存在清单也能通过 _run_tool 分派 preview(不要求 MCP enabled/ensure_ready)
out_tr = TR._run_tool("mcp_manage", json.dumps(
    {"action": "install", "name": "fresh1", "command": "echo", "args": ["hi"]}))
ck("F5 _run_tool 分派 mcp_manage preview 成功(不依赖 MCP 启用)",
   "即将写入" in out_tr and "未写入" in out_tr, out_tr[:180])
ck("F6 preview 未创建被删清单", not os.path.exists(cfg7))

# 收尾
R._CONFIRM_HOOK[0] = _ORIG_HOOK
shutil.rmtree(W0, ignore_errors=True)
print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
sys.exit(0 if F == 0 else 1)
