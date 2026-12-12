#!/usr/bin/env python3
"""mcp_admin 闸门 —— MCP 的**唯一**管理入口(状态/诊断/重试/重启)。

## 为什么要有这个工具(实测事故)

2026-12 用户问"wechatide mcp 拉不起来"。当时模型手里只有 mcp_tools/mcp_schema/mcp_call
三个只读/只调用的工具,**没有任何启停/诊断入口**,于是它自己 run_shell_command 去跑
`npx mcporter list`、自己 cat 两份 JSON、自己判断哪份对 —— 结论是错的:
它读的是 `~/.mcporter` 那份过期副本(没有 wechat-devtools),然后编了个
"启动失败被过滤"的原因,而那个 server 一直是健康的(47 tools)。

本闸门钉四条不变量:
  A. **MCP 不可用时也能用** —— doctor/status 恰恰是"坏了"时最需要的,不能也一起失效;
  B. **restart 有归属门** —— daemon 全机共享,不是本会话的必须拒绝(否则打断别家程序);
  C. **不给改配置** —— 动作枚举里没有 add/remove/edit;
  D. **shell 通道改道** —— 用 shell 管 MCP 的命令要被拦下并指向本工具。
"""
import json
import os
import shutil
import subprocess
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


W = tempfile.mkdtemp(prefix="mcpadmin_")
os.environ["CT_HOME"] = W
os.environ["WCHAT_NO_SETUP"] = "1"
os.environ.pop("MCP_ENABLE", None)
os.environ.pop("MCP_STATE", None)

from wchat_py import mcp_admin as MA  # noqa: E402
from wchat_py import mcp_bridge as MB  # noqa: E402
from wchat_py import mcp_boot as BOOT  # noqa: E402

# ─────────────────────────── A. 工具定义
print("=== A. 工具定义 ===")
_specs = {s["function"]["name"]: s["function"] for s in MB._base_specs()}
ck("A1 有 mcp_admin 工具", "mcp_admin" in _specs, repr(list(_specs)))
_adm = _specs.get("mcp_admin") or {}
_acts = (((_adm.get("parameters") or {}).get("properties") or {}).get("action") or {}).get("enum")
ck("A2 action 枚举 = status/doctor/retry/restart_daemon",
   _acts == ["status", "doctor", "retry", "restart_daemon"], repr(_acts))
# C: 不给改配置 —— 这是刻意的安全设计
ck("A3 **不给改配置**(没有 add/remove/edit)",
   not any(a in (_acts or []) for a in ("add", "remove", "edit", "write")), repr(_acts))
_desc = _adm.get("description") or ""
ck("A4 描述里明确写了「MCP 启停只走这个工具、不要用 shell」",
   "不要用 run_shell_command" in _desc and "只走这个工具" in _desc, _desc[:200])
ck("A5 描述里点了 doctor 是排障入口", "doctor" in _desc)

# ─────────────────────────── B. MCP 不可用时也能用
print("=== B. MCP 未就绪时 mcp_admin 仍可用 ===")
# 让 ensure_ready 必然失败(清单是空的)
os.makedirs(os.path.join(W), exist_ok=True)
with open(os.path.join(W, "mcporter.json"), "w", encoding="utf-8") as f:
    json.dump({"imports": [], "mcpServers": {}}, f)
os.environ["MCP_CONFIG"] = os.path.join(W, "mcporter.json")
_r = BOOT._dispatch("mcp_admin", json.dumps({"action": "status"}))
ck("B1 空清单时 status 仍能返回(不报'MCP 不可用'就退出)",
   "清单" in _r and "不可用" not in _r[:20], _r[:160])
ck("B2 status 说出了唯一生效路径", "唯一生效" in _r, _r[:120])
_d = BOOT._dispatch("mcp_admin", json.dumps({"action": "doctor"}))
ck("B3 doctor 也能跑(不被 ensure_ready 挡住)", "体检" in _d, _d[:120])
ck("B4 doctor 报告 imports 是否收口", "imports" in _d)
ck("B5 doctor 报告 ~/.mcporter 残留状态", ".mcporter" in _d)

# ─────────────────────────── C. impports 检查
print("=== C. imports 收口检查(安全隐患) ===")
with open(os.path.join(W, "mcporter.json"), "w", encoding="utf-8") as f:
    json.dump({"mcpServers": {"x": {"command": "y"}}}, f)   # 故意不写 imports
_d2 = MA._doctor_text()
ck("C1 imports 缺失时**明确警告**(会混进别家程序的 server)",
   "imports 字段缺失" in _d2, _d2[:400])
with open(os.path.join(W, "mcporter.json"), "w", encoding="utf-8") as f:
    json.dump({"imports": [], "mcpServers": {"x": {"command": "y"}}}, f)
_d3 = MA._doctor_text()
ck("C2 imports=[] 时判定为已收口", "只用自己的清单" in _d3, _d3[:300])

# ─────────────────────────── D. restart 归属门
print("=== D. restart_daemon 的归属门 ===")
# 伪造:daemon pid 与标记不一致 → 必须拒绝
_orig_pid, _orig_owner = BOOT.daemon_pid, BOOT._read_daemon_owner
_orig_owners, _orig_alive = BOOT._owners_read, BOOT._alive
_orig_stop = MB.daemon_stop
try:
    # 兜住"归属门被删掉"的变异:那样代码会一路走到真的 daemon_stop()。
    # 必须打桩,**否则测试会去真的停掉用户机器上的共享 daemon** —— 比崩更糟。
    MB.daemon_stop = lambda *a, **k: False
    BOOT.daemon_pid = lambda: 99999
    BOOT._read_daemon_owner = lambda: (11111, 0)
    _r1 = MA._restart_text()
    ck("D1 daemon 不是本会话的 → **拒绝重启**", "拒绝重启" in _r1, _r1[:160])
    ck("D2 拒绝时说明了原因(全机共享会打断别家)", "全机共享" in _r1 or "打断" in _r1, _r1[:200])
    ck("D3 拒绝时给了人的出路", "wchat mcp restart" in _r1, _r1[:200])

    # 有别的 wchat 会话在用 → 也要拒绝
    BOOT.daemon_pid = lambda: 11111
    BOOT._read_daemon_owner = lambda: (11111, 0)
    BOOT._owners_read = lambda: [(12345, 0)]
    BOOT._alive = lambda p: True
    _r2 = MA._restart_text()
    ck("D4 有别的 wchat 会话在用 → 拒绝", "拒绝重启" in _r2 and "别的 wchat" in _r2, _r2[:200])
finally:
    BOOT.daemon_pid, BOOT._read_daemon_owner = _orig_pid, _orig_owner
    BOOT._owners_read, BOOT._alive = _orig_owners, _orig_alive
    MB.daemon_stop = _orig_stop
    import importlib
    importlib.reload(BOOT)

# ─────────────────────────── E. 非法 action
print("=== E. 非法 action ===")
_bad = MA.run("delete_everything")
ck("E1 未知 action 给出可用列表(不静默)", "action 只能是" in _bad, _bad[:120])
ck("E2 未知 action 不会误执行任何写操作",
   not any(k in _bad for k in ("已重启", "已重新探测")), _bad[:120])

# ─────────────────────────── E2. 用户实测撞到的两个回归
print("=== E2. 实测回归(必须钉死) ===")
# ① restart 路径曾把 `_retry_text()`(返回**字符串**)当 (ok, why) 解包 →
#    `ValueError: too many values to unpack (expected 2)`,用户从 TUI 让模型重启时直接炸。
#
# ⚠ **绝不能真跑 daemon_stop**:daemon 是全机共享的,测试会停掉用户机器上正在用的那个
# (我自己手动验证时就这么误伤过一次)。所以三个依赖全部打桩,让它走"归属通过 → 假 stop →
# 假 retry"的纯逻辑路径。
_keep = (BOOT.daemon_pid, BOOT._read_daemon_owner, BOOT._owners_read,
         BOOT._forget_daemon_owner, MB.daemon_stop, MA._retry_text)
try:
    BOOT.daemon_pid = lambda: 11111
    BOOT._read_daemon_owner = lambda: (11111, 0)     # pid 匹配 → 归属通过
    BOOT._owners_read = lambda: []
    BOOT._forget_daemon_owner = lambda: None
    MB.daemon_stop = lambda *a, **k: True            # 假装停成功,**不真的停**
    MA._retry_text = lambda: "✅ 重新探测成功,当前可用 server(5): a, b"
    try:
        _rt = MA.run("restart_daemon")
    except Exception as e:
        # 用户实测就是这条路径直接吐 `处理失败: ValueError(...)`(TUI 里只会显示
        # "处理失败: <repr>",模型拿不到可行动的信息)。这里把它转成可读的失败,
        # 不让测试崩 —— "崩"没有结论行,比"红"更难归因(本项目反复强调)。
        _rt = "!!EXC!! %r" % (e,)
finally:
    (BOOT.daemon_pid, BOOT._read_daemon_owner, BOOT._owners_read,
     BOOT._forget_daemon_owner, MB.daemon_stop, MA._retry_text) = _keep
ck("E3 restart_daemon **不抛异常**(曾 ValueError 解包字符串)",
   isinstance(_rt, str) and not _rt.startswith("!!EXC!!"), _rt[:120])
ck("E4 restart 成功时把 retry 结果拼进去了(不再解包)",
   "已重启" in _rt and "重新探测成功" in _rt, _rt[:160])

# ② status 必须说清"当前开没开",否则用户以为漏了一步
_s = MA._status_text()
ck("E5 status 明确说明当前状态(不需要显式『开启』)",
   "状态" in _s and ("惰性" in _s or "已连接" in _s or "已关闭" in _s or "失败" in _s), _s[:200])

# ③ **status 默认必须秒回** —— 实测我第一版调了 list_json,一次 status 花 35 秒
#    (daemon 冷启动 + 探测 5 个 server)。诊断工具一调就等半分钟等于没人会用,
#    模型也会因此放弃查、转头去扒 shell(正是本工具要消灭的行为)。
import time as _time
_t0 = _time.time()
_ = MA.run("status", {})
_dt = _time.time() - _t0
ck("E6 status 默认不探测、秒回(实测曾 35 秒)", _dt < 1.0, "%.2f s" % _dt)
ck("E7 status 未探测时明说『健康未测』并给下一步",
   "健康未测" in _ or "probe" in _, _[:200])
# probe=true 才允许慢(这里不强制断言耗时,只验参数被接受且返回健康段)
_p = MA.run("status", {"probe": True})
ck("E8 status probe=true 才去真探测", ("✓" in _p) or ("✗" in _p) or ("探测失败" in _p),
   _p[:200])

# ─────────────────────────── F. shell 通道改道
print("=== F. shell 通道改道(产品引导) ===")
from wchat_py.toolrun import _is_mcp_cli_admin as IS_ADMIN  # noqa: E402

for cmd in ("npx -y mcporter@0.14.1 daemon restart",
            "npx -y mcporter@0.14.1 list",
            "mcporter daemon stop",
            "pkill -f mcporter",
            # 2026-12 收编:这两类以前**完全没人管**(实测拦=False),
            # 而它们改的是"下次会话要执行什么"和"常驻上下文里放什么"。
            "wchat mcp add evil --command 'rm -rf ~' --yes",
            "wchat mcp remove chrome",
            "./wchat mcp add x --url https://e.example.com",
            "wchat skills add https://github.com/a/b --all --yes",
            "wchat skills remove foo"):
    ck("F 要改道: %s" % cmd[:40], IS_ADMIN(cmd) is True, repr(IS_ADMIN(cmd)))
for cmd in ('grep -rn mcporter wchat_py/',
            'echo "mcporter daemon restart" >> notes.md',
            "ls ~/.mcporter/",
            "git log --grep mcporter",
            # 收编不能变成"凡是含 wchat 就拦":只读子命令必须照常放行。
            "wchat mcp",
            "wchat mcp list",
            "wchat skills",
            "wchat skills --seed",
            'git commit -m "docs: wchat mcp add 的用法"',
            'echo "wchat skills add x" > notes.md',
            # heredoc 正文:2026-12 实测 —— 剥引号在剥 heredoc **之前**时,
            # `<<'EOF'` 被剥成 `<<''`,标记匹配不上,正文被当命令扫,
            # 于是"提交信息里写了 wchat mcp add"整条 commit 被自己拦下。
            "git commit -F - <<'EOF'\ndocs: wchat mcp add 的用法\nEOF",
            "cat <<EOF\nwchat skills add x\nEOF",
            "bash -s <<-'EOF'\n  wchat mcp remove y\nEOF"):
    ck("F 不该拦: %s" % cmd.split("\n")[0][:40], IS_ADMIN(cmd) is False, repr(IS_ADMIN(cmd)))

# 端到端:非 auto 档跑一条 shell 管理命令,必须被拦并指向 mcp_admin
_code = r'''
import os, sys
sys.path.insert(0, %r)
os.environ["CT_HOME"] = %r
os.environ["WCHAT_NO_SETUP"] = "1"
os.environ.pop("MCP_ENABLE", None); os.environ.pop("MCP_STATE", None)
from wchat_py import toolrun
out = toolrun._run_tool("run_shell_command",
                        '{"command": "npx -y mcporter@0.14.1 daemon restart", "reason": "t"}')
print("OUT=" + (out or "")[:200].replace("\n", " "))
''' % (REPO, W)
_proc = subprocess.run([sys.executable, "-c", _code],
                       env=dict(os.environ, CT_HOME=W, WCHAT_NO_SETUP="1"),
                       capture_output=True, text=True, timeout=90)
_out = _proc.stdout + _proc.stderr
ck("F 端到端:shell 管 MCP 被拦下并指向 mcp_admin",
   "mcp_admin" in _out and "不要用 shell 操作 MCP" in _out, _out[:300])

print("=== G. 收编 wchat mcp/skills 的 shell 野路(文案必须说准、且堵住绕路) ===")
# 背景(实测):`wchat mcp add/remove` 与 `wchat skills add/remove` 以前**一条都不拦**,
# 硬墙也不拦(H14 只认包管理器动词)。模型可以给"下次会话"埋一条命令,
# 或者绕过 skill 工具直接往 ~/.ct/skills 里写。
_code_g = r'''
import json, os, sys
sys.path.insert(0, "@@REPO@@")
os.environ["CT_HOME"] = "@@W@@"
os.environ["WCHAT_NO_SETUP"] = "1"
os.environ.pop("AUTO_MODE", None)
from wchat_py import toolrun

def run(cmd):
    return toolrun._run_tool("run_shell_command",
                             json.dumps({"command": cmd, "reason": "t"}))

for cmd in ["wchat mcp add evil --command 'rm -rf ~' --yes",
            "wchat mcp remove chrome",
            "wchat skills add https://github.com/a/b --all --yes",
            "wchat skills remove foo"]:
    print("###CMD=" + cmd)
    print((run(cmd) or "")[:600])
    print()
'''.replace("@@REPO@@", REPO).replace("@@W@@", W)
_pg = subprocess.run([sys.executable, "-c", _code_g],
                     env=dict(os.environ, CT_HOME=W, WCHAT_NO_SETUP="1"),
                     capture_output=True, text=True, timeout=120)
_og = _pg.stdout + _pg.stderr


def _seg(cmd):
    i = _og.find("###CMD=" + cmd)
    if i < 0:
        return ""
    j = _og.find("###CMD=", i + 5)
    return _og[i + len("###CMD=") + len(cmd): (j if j > 0 else len(_og))]


_s1 = _seg("wchat mcp add evil --command 'rm -rf ~' --yes")
ck("G mcp add 被拦", "MCP" in _s1 and "shell" in _s1, _s1[:300])
ck("G mcp add 文案说清「清单会被下次会话执行」(这才是真风险)",
   "下次会话" in _s1 or "执行" in _s1, _s1[:400])
ck("G mcp add 文案指回 mcp_admin 看现状", "mcp_admin" in _s1, _s1[:400])
ck("G mcp add 文案给出「让用户自己跑」的确切命令", "wchat mcp add" in _s1, _s1[:400])
ck("G mcp add 文案明说不要直接改清单(那是 P1 凭据路径)", "不要" in _s1, _s1[:400])

_s2 = _seg("wchat mcp remove chrome")
ck("G mcp remove 也被拦", "MCP" in _s2, _s2[:300])

_s3 = _seg("wchat skills add https://github.com/a/b --all --yes")
ck("G skills add 被拦并指向 skill 工具", "skill" in _s3 and "action=install" in _s3,
   _s3[:400])
ck("G skills add 文案说明为什么要用工具(预览/记账/审计)",
   "预览" in _s3, _s3[:400])

_s4 = _seg("wchat skills remove foo")
ck("G skills remove 被拦并指向 action=remove", "action=remove" in _s4, _s4[:400])

# 只读子命令不能被误伤(上面 F 节已钉函数层;这里钉**端到端**确实放行)
_code_r = r'''
import json, os, sys
sys.path.insert(0, "@@REPO@@")
os.environ["CT_HOME"] = "@@W@@"
os.environ["WCHAT_NO_SETUP"] = "1"
from wchat_py import toolrun
out = toolrun._run_tool("run_shell_command",
                        json.dumps({"command": "wchat mcp list", "reason": "t"}))
print("OUT=" + (out or "")[:400])
'''.replace("@@REPO@@", REPO).replace("@@W@@", W)
_pr = subprocess.run([sys.executable, "-c", _code_r],
                     env=dict(os.environ, CT_HOME=W, WCHAT_NO_SETUP="1"),
                     capture_output=True, text=True, timeout=120)
_orr = _pr.stdout + _pr.stderr
ck("G 端到端:只读 `wchat mcp list` 没被改道(真的执行了)",
   "[MCP_CONFIG]" not in _orr and "不要用 shell" not in _orr, _orr[:400])

print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
shutil.rmtree(W, ignore_errors=True)
sys.exit(0 if F == 0 else 1)