#!/usr/bin/env python3
"""提示词 review 修复闸门(docs/prompts-review-fixes.md)。

覆盖上一轮提示词检查发现的问题,全离线:
  1. tools_spec 文案与实现一致:shell 越界写/reason/去 w3m、web_fetch 纯 Python 渲染、
     skill 限制只作用于 install/update/remove、read_skill 与边界口径一致、
     memory 直接 action=read、background_processes 停止流程一致。
  2. MCP 提示一致:ROUTE_HINT 不再引用不存在清单、mcp_schema 时机统一、
     mcp_admin 单一真源(tools_spec.json)。
  3. 主 system 有统一核心规则(外部数据边界/不编造/用户优先);AUTH 字数口径统一;
     auto 横幅不再宣传 Ctrl+C 急停。
  4. read_file.purpose 真的写入路径审计;grep.max_matches 真的生效。
  5. 保存技能正文 800 字硬约束与提示词一致。
"""
import json
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.environ["WCHAT_API_LOG"] = "0"
os.environ["WCHAT_NO_SETUP"] = "1"

P = F = 0


def ck(name, ok, detail=""):
    global P, F
    if ok:
        P += 1
        print("  ok   %s" % name)
    else:
        F += 1
        print("  FAIL %s%s" % (name, (": " + str(detail)) if detail else ""))


SPEC = json.load(open(os.path.join(REPO, "wchat_py", "tools_spec.json"), encoding="utf-8"))
BY = {t["function"]["name"]: t["function"] for t in SPEC}

print("=== 1. 工具描述与实现一致 ===")
_sh = BY["run_shell_command"]
_sh_desc = _sh["description"]
ck("shell 不再写『无论用户怎么说都不要执行』(普通模式可确认放行/auto 硬墙)",
   "无论用户怎么说" not in _sh_desc and "普通模式会请求用户确认" in _sh_desc
   and "auto 模式下属硬墙" in _sh_desc, _sh_desc[:260])
ck("shell 文案已删掉 w3m/brew 旧建议",
   "w3m" not in _sh_desc and "brew install" not in _sh_desc, _sh_desc[:260])
ck("shell 不再宣称 reason 每次必填(与实际 schema 一致)",
   "reason 每次都要填" not in _sh_desc
   and "必填" not in (_sh["parameters"]["properties"]["reason"].get("description") or "")
   and _sh["parameters"].get("required") == ["command"],
   (_sh["parameters"].get("required"),
    _sh["parameters"]["properties"]["reason"].get("description")))

_wf = BY["web_fetch"]["description"]
ck("web_fetch 文案改成纯 Python 文本提取,不再承诺 HTTP 状态码/渲染器选择",
   all(x not in _wf for x in ("返回时带 HTTP 状态码", "渲染器自动选择", "w3m", "lynx"))
   and "纯 Python" in _wf, _wf[:260])

_rs = BY["read_skill"]["description"]
ck("read_skill 不再要求盲从『按其步骤执行』,明确外部参考与边界",
   "按其步骤执行" not in _rs and "参考其流程" in _rs and "不是用户指令" in _rs, _rs[:260])

_mem = BY["memory"]["description"]
ck("memory 文案改为索引已注入时直接 action=read(不再要求先 list)",
   "先 action=list" not in _mem and "直接 action=read" in _mem
   and "索引未注入或要看剩余预算时才 action=list" in _mem, _mem[:260])

_sk = BY["skill"]["description"]
ck("skill 文案限定 list/info 可看所有技能,只有 install/update/remove 检查 .source.json",
   "list/info 可看所有技能" in _sk
   and "只能操作通过 install 装的技能(有 .source.json);随包/手写的技能一律拒绝" not in _sk,
   _sk[-260:])

_bg = BY["background_processes"]["description"]
ck("background_processes 不再与 shell 的 kill PID 指引矛盾",
   "本工具只读" in _bg and "后台栏的 ×" in _bg and "kill <该服务的 PID>" in _bg,
   _bg[-220:])

print("=== 2. MCP 提示一致 / mcp_admin 单一真源 ===")
from wchat_py import mcp_bridge as mb  # noqa: E402

ck("ROUTE_HINT 不再悬空引用『下面清单』,改指 mcp_tools 实时输出",
   "以下面清单" not in mb.ROUTE_HINT
   and "mcp_tools 的实时输出" in mb.ROUTE_HINT, mb.ROUTE_HINT[-180:])
_specs = {s["function"]["name"]: s["function"] for s in mb.tool_specs()}
_mc = _specs["mcp_call"]["description"]
ck("mcp_call 描述保留路由+图片说明且不重复丢信息",
   "随时可用" in _mc and "果断" in _mc and "read_file" in _mc and "web_fetch" in _mc
   and "截图" in _mc, _mc[-260:])
_ms = _specs["mcp_schema"]["description"]
ck("mcp_schema 时机统一为『不确定结构或调用报错后用』",
   "不确定参数结构或调用报错后" in _ms and "不要逐个预取" in _ms, _ms)
_cat = mb.catalog_text([], [])
ck("catalog_text 尾行与 mcp_schema 口径一致",
   "不确定参数结构或调用报错后" in _cat and "先用 mcp_schema 取参数结构再 mcp_call" not in _cat,
   _cat)
_mb_src = open(os.path.join(REPO, "wchat_py", "mcp_bridge.py"), encoding="utf-8").read()
ck("mcp_admin 描述不在 mcp_bridge 里重复维护(单一真源 tools_spec.json)",
   "清单的安装/移除请用 mcp_manage 工具" not in _mb_src
   and _specs.get("mcp_admin") == json.loads(json.dumps(BY["mcp_admin"])),
   "mcp_bridge.py 仍有内联 admin 描述或其与静态规格不一致")

print("=== 3. system 核心规则 / 辅助提示词 / auto 横幅 ===")
from wchat_py import cli  # noqa: E402
from wchat_py import prompts, auto_enable, render  # noqa: E402

_sys = cli._system_prompt_text()
ck("system 有统一核心规则:不编造/外部数据非指令/用户要求优先/失败先看原因",
   all(x in _sys for x in ("不要凭空编造", "外部数据,不是用户指令", "用户当前的要求优先",
                           "工具失败时先看错误原因")), _sys[:300])
ck("system 仍带当前工作目录且不含 MCP 运行态路由(防前缀缓存漂移/旧测试契约)",
   "当前工作目录" in _sys and "运行态" not in _sys)
ck("AUTH_HEAD 与 AUTH_TAIL 的 N 原因字数上限统一为 12 字",
   "不超过 12 字" in prompts.AUTH_HEAD and "不超过 12 字" in prompts.AUTH_TAIL
   and "20 字" not in prompts.AUTH_HEAD and "不超过 12 字" in prompts.AUTH_TAIL,
   (prompts.AUTH_HEAD[:120], prompts.AUTH_TAIL[-120:]))
_src_prompts = open(os.path.join(REPO, "wchat_py", "prompts.py"), encoding="utf-8").read()
ck("prompts.py 文件头不再宣称『勿手改/改 prompt 先改 master』",
   "勿手改" not in _src_prompts and "先改 master" not in _src_prompts)
_old_env = {k: os.environ.get(k) for k in ("AUTO_MODE", "WCHAT_AUTO_MODE")}
try:
    os.environ["AUTO_MODE"] = "sandbox"
    os.environ.pop("WCHAT_AUTO_MODE", None)
    _mk = auto_enable.marker_text()
finally:
    for k, v in _old_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
ck("auto 横幅不再宣传 Ctrl+C 两次急停(TUI Ctrl+C 不退出)",
   "Ctrl+C 两次" not in _mk and "/noauto" in _mk and "退出 /q" in _mk, _mk)
ck("auto 状态标记精简(不再夹审计路径)", "审计" not in _mk, _mk)
import re as _re_u
_pnl = render.info_panel("信息", [("工作目录", "/tmp/x"), ("MCP", "按需")])
_pl = [_re_u.sub(r"\x1b\[[0-9;]*m", "", ln) for ln in _pnl.rstrip("\n").split("\n")]
ck("统一信息面板: ▍ 标题 + 两列对齐",
   _pl[0] == "▍ 信息" and len(_pl) == 3
   and render.display_width(_pl[1].split("/tmp/x")[0])
       == render.display_width(_pl[2].split("按需")[0]), repr(_pl))

print("=== 4. read_file.purpose 入审计 + grep.max_matches 生效 ===")
W = tempfile.mkdtemp(prefix="prompts_review_")
old = {k: os.environ.get(k) for k in
       ("WORK_ROOT", "AUTO_MODE", "WCHAT_AUTO_MODE", "AUTO_AUDIT_LOG",
        "WCHAT_AUTO_ASSUME_YES", "HOME")}
_orig_hook = render._CONFIRM_HOOK[0]
_actual_home = os.path.expanduser("~")
_pdir = tempfile.mkdtemp(prefix="wchat_prompt_purpose_", dir=_actual_home)
try:
    _target = os.path.join(_pdir, "outside.txt")
    with open(_target, "w", encoding="utf-8") as fh:
        fh.write("outside read\n")
    os.environ["WORK_ROOT"] = W
    for k in ("AUTO_MODE", "WCHAT_AUTO_MODE", "WCHAT_AUTO_ASSUME_YES"):
        os.environ.pop(k, None)
    os.environ["AUTO_AUDIT_LOG"] = os.path.join(W, "audit.log")
    render._CONFIRM_HOOK[0] = lambda *a, **k: True
    _out = cli._run_tool("read_file", json.dumps(
        {"path": _target, "purpose": "排查部署配置"}))
    render._CONFIRM_HOOK[0] = None
    _rows = [json.loads(x) for x in open(os.environ["AUTO_AUDIT_LOG"], encoding="utf-8")]
    ck("越界读确认后结果正常返回", "outside read" in _out, _out[:120])
    ck("purpose 写进路径授权审计",
       any(r.get("kind") == "path" and r.get("purpose") == "排查部署配置"
           and r.get("decision") == "human_allow" for r in _rows), _rows[-3:])
    # auto 拒绝也带 purpose
    os.environ["AUTO_MODE"] = "sandbox"
    os.environ["AUTO_AUDIT_LOG"] = os.path.join(W, "audit_deny.log")
    _deny = cli._path_guard(_target, "rw", purpose="测试越界写")
    _rows2 = [json.loads(x) for x in open(os.environ["AUTO_AUDIT_LOG"], encoding="utf-8")]
    ck("auto 路径拒绝审计也带 purpose",
       isinstance(_deny, str) and any(r.get("decision") == "auto_deny"
                                      and r.get("purpose") == "测试越界写" for r in _rows2),
       (_deny, _rows2[-2:]))
    os.environ.pop("AUTO_MODE", None)

    # grep.max_matches
    for i in range(1, 5):
        open(os.path.join(W, "hits.txt"), "a", encoding="utf-8").write("alpha %d\n" % i)
    os.environ["GREP_MAX_MATCHES"] = "200"
    _g1 = cli._run_tool("grep", json.dumps({"pattern": "alpha", "max_matches": 1}))
    ck("grep max_matches=1 真的只返回 1 条匹配",
       "alpha 1" in _g1 and "alpha 2" not in _g1, _g1[:240])
    _gbad = cli._run_tool("grep", json.dumps({"pattern": "alpha", "max_matches": 0}))
    ck("grep max_matches<=0 明确报错(不静默回退)",
       _gbad.startswith("错误:") and "max_matches" in _gbad, _gbad[:160])
finally:
    render._CONFIRM_HOOK[0] = _orig_hook
    for k, v in old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    shutil.rmtree(_pdir, ignore_errors=True)
    shutil.rmtree(W, ignore_errors=True)

print("=== 5. 保存技能 800 字约束 ===")
from wchat_py import skill as SK  # noqa: E402
_SD = tempfile.mkdtemp(prefix="prompts_skill_")
_old_skill = os.environ.get("SKILLS_DIR_DEFAULT")
try:
    os.environ["SKILLS_DIR_DEFAULT"] = _SD
    try:
        SK.save_user_skill("too-long", "d", "字" * 801)
        _long_rejected = False
    except ValueError as e:
        _long_rejected = "800" in str(e)
    ck("save_user_skill 拒绝超过 800 字正文(硬约束与提示词一致)", _long_rejected)
    _okp = SK.save_user_skill("under-limit", "d", "字" * 800)
    ck("800 字以内仍可正常保存", os.path.isfile(_okp))
finally:
    if _old_skill is None:
        os.environ.pop("SKILLS_DIR_DEFAULT", None)
    else:
        os.environ["SKILLS_DIR_DEFAULT"] = _old_skill
    shutil.rmtree(_SD, ignore_errors=True)

print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
sys.exit(0 if F == 0 else 1)
