#!/usr/bin/env python3
"""技能安装**工具化**闸门(把 skills add 的能力下放给模型)。

分三段,对应三次独立提交:
  1. 授权参数: `--allow-install` / `--allow-skill-install` 要真的被 `cli.parse` 认,
     并且真的落到 `WCHAT_INSTALL_ALLOW` / `WCHAT_ALLOW_SKILL_INSTALL`。
     (2026-12 实测:`--allow-install` 在 Python 侧**根本没被解析**,
      `hardwall.py` 那个 `WCHAT_INSTALL_ALLOW` 分支是死代码,而 help 里向用户承诺了它。)
  2. `skillinstall.preview_and_install()`: 预览与安装的**纯函数化**(CLI 与工具共用一份)。
  3. `skill_tool.run()`: 模型可调的工具层(默认只预览;落盘要人逐字 yes / auto 点名)。

**全离线**:所有"仓库"都是临时目录里现造的,不联网、不装依赖。

用法: python3 tests/skill_install_tool_test.py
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


W = tempfile.mkdtemp(prefix="skill_tool_gate_")
os.environ["CT_HOME"] = os.path.join(W, "ct")
SKILLS = os.path.join(W, "ct", "skills")
os.environ["SKILLS_DIR_DEFAULT"] = SKILLS
os.environ["WCHAT_NO_SETUP"] = "1"


def mk_skill(path, name="demo", desc="演示技能,用于闸门"):
    os.makedirs(path, exist_ok=True)
    with open(os.path.join(path, "SKILL.md"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: %s\ndescription: %s\n---\n\n正文\n" % (name, desc))
    return path


def git_repo(path):
    subprocess.run(["git", "init", "-q", path], check=True)
    subprocess.run(["git", "-C", path, "add", "-A"], check=True)
    subprocess.run(["git", "-C", path, "-c", "user.email=a@b", "-c", "user.name=a",
                    "commit", "-qm", "init"], check=True)
    return path


# ─────────────────────────────────────────────────────────── 1. 授权参数
print("=== 1. 授权参数:--allow-install / --allow-skill-install 必须真被解析 ===")
from wchat_py.cli import parse  # noqa: E402

_st = parse(["--allow-install", "brew,git"])
ck("--allow-install brew,git → 逗号切分并归一化",
   _st.get("allow_install") == "brew\ngit", repr(_st.get("allow_install")))
ck("--allow-install 裸参数 → 全开(*)",
   parse(["--allow-install"]).get("allow_install") == "*",
   repr(parse(["--allow-install"]).get("allow_install")))
_sw = parse(["--allow-install", "-st"])
ck("--allow-install 后跟 -st → 全开,且不吞掉 -st",
   _sw.get("allow_install") == "*" and _sw.get("quick_mode") == "1", repr(_sw))
ck("--allow-install=brew 的 = 形式也认",
   parse(["--allow-install=brew"]).get("allow_install") == "brew",
   repr(parse(["--allow-install=brew"]).get("allow_install")))
ck("默认未授权(空串,绝不默认放行)",
   parse([]).get("allow_install") == "", repr(parse([]).get("allow_install")))

_si = parse(["--allow-skill-install", "https://github.com/A/B"])
ck("--allow-skill-install 收下来源", _si.get("allow_skill_install") not in (None, ""),
   repr(_si.get("allow_skill_install")))
ck("--allow-skill-install 裸参数 → 全开(*)",
   parse(["--allow-skill-install"]).get("allow_skill_install") == "*")
ck("--allow-skill-install 与 --allow-write 互不干扰",
   parse(["--allow-skill-install", "x/y", "--allow-write", W]).get("allow_rw", "").strip() != ""
   and parse(["--allow-skill-install", "x/y"]).get("allow_rw", "") == "",
   repr(parse(["--allow-skill-install", "x/y", "--allow-write", W])))

print("=== 1b. 授权必须真的落到环境变量(走 cli.main 全链路,不只测 parse) ===")
_d = tempfile.mkdtemp(prefix="skilltool_env_")
_env = dict(os.environ, HOME=_d, CT_HOME=os.path.join(_d, ".ct"), WCHAT_NO_SETUP="1")
for _k in ("WCHAT_INSTALL_ALLOW", "WCHAT_ALLOW_SKILL_INSTALL"):
    _env.pop(_k, None)
_code = ("import os,sys\n"
         "sys.path.insert(0, %r)\n"
         "from wchat_py import cli\n"
         "rc = cli.main(%r + ['-u'])\n"
         "print('INSTALL=', os.environ.get('WCHAT_INSTALL_ALLOW'))\n"
         "print('SKILLINST=', os.environ.get('WCHAT_ALLOW_SKILL_INSTALL'))\n")


def _run_main(args):
    r = subprocess.run([sys.executable, "-c", _code % (REPO, args)],
                       capture_output=True, text=True, env=_env)
    return r.stdout + r.stderr


_out = _run_main(["--allow-install", "brew,git"])
ck("cli.main 把 --allow-install 落到 WCHAT_INSTALL_ALLOW(hardwall 真读的那个名)",
   "INSTALL= brew" in _out.replace("\n", " ") or "INSTALL=brew" in _out, _out[-300:])
_out2 = _run_main(["--allow-skill-install", "https://github.com/a/b"])
ck("cli.main 把 --allow-skill-install 落到 WCHAT_ALLOW_SKILL_INSTALL",
   "SKILLINST=" in _out2 and "github.com/a/b" in _out2, _out2[-300:])

print("=== 1c. 修好后 hardwall 的安装白名单不再是死代码 ===")
from wchat_py.hardwall import detail as _hd_detail  # noqa: E402

_old = os.environ.get("WCHAT_INSTALL_ALLOW")
try:
    os.environ.pop("WCHAT_INSTALL_ALLOW", None)
    ck("未授权:npm install 仍被 H14 拦",
       _hd_detail("npm install lodash", False)[0] == "H14",
       repr(_hd_detail("npm install lodash", False)[0]))
    os.environ["WCHAT_INSTALL_ALLOW"] = "lodash"
    ck("点名 lodash 后:npm install lodash 放行(白名单分支不再是死代码)",
       _hd_detail("npm install lodash", False)[0] == "", 
       repr(_hd_detail("npm install lodash", False)))
    ck("点名 lodash 后:装别的包仍拦(名单只放点过的)",
       _hd_detail("npm install leftpad", False)[0] == "H14",
       repr(_hd_detail("npm install leftpad", False)[0]))
    os.environ["WCHAT_INSTALL_ALLOW"] = "*"
    ck("全开(*):任意包名放行",
       _hd_detail("npm install leftpad", False)[0] == "",
       repr(_hd_detail("npm install leftpad", False)))
    ck("换源即使全开也拒(这条不放开)",
       _hd_detail("npm install x --registry https://evil.example.com", False)[0] == "H14",
       repr(_hd_detail("npm install x --registry https://evil.example.com", False)[0]))
finally:
    if _old is None:
        os.environ.pop("WCHAT_INSTALL_ALLOW", None)
    else:
        os.environ["WCHAT_INSTALL_ALLOW"] = _old

print("=== 2. preview_and_install: 预览/落盘抽成纯函数(CLI 与工具共用一份) ===")
# 为什么必须是纯函数:工具层要把它返回的文本原样交给模型,**不能 print**(TUI 里
# 直接写 stdout 会与界面抢屏,而且内容进不了 tool 消息)。所以输出的唯一形式是返回值。
import contextlib  # noqa: E402
import io  # noqa: E402

from wchat_py import skillinstall as SI  # noqa: E402

_pv = getattr(SI, "preview_and_install", None)


def _call(*a, **kw):
    """调用被测入口。函数还不存在/内部抛错时也返回结构化结果 —— 闸门必须跑到底出结论行。"""
    if _pv is None:
        return {"ok": False, "stage": "missing", "text": "preview_and_install 不存在"}
    try:
        return _pv(*a, **kw) or {}
    except Exception as _e:                      # noqa: BLE001
        return {"ok": False, "stage": "error", "text": "%s: %s" % (type(_e).__name__, _e)}


_r2 = os.path.join(W, "r_pv")
mk_skill(os.path.join(_r2, "skills", "peek"), "peek", "预览用技能")
git_repo(_r2)

_res = _call(_r2, dry_run=True)
ck("dry_run:stage=preview 且 ok", _res.get("stage") == "preview" and _res.get("ok"),
   repr(_res)[:240])
ck("dry_run 真的不落盘", not os.path.exists(os.path.join(SKILLS, "peek")))
ck("预览文本含来源/技能名/文件数",
   all(k in (_res.get("text") or "") for k in ("来源", "peek", "文件")),
   (_res.get("text") or "")[:240])
_buf = io.StringIO()
with contextlib.redirect_stdout(_buf):
    _call(_r2, dry_run=True)
ck("纯函数:一个字节都不往 stdout 打(内容全在返回值里)",
   _buf.getvalue() == "", repr(_buf.getvalue()[:120]))

# 默认值是这条设计的核心红线:不传 dry_run 就必须只预览。没有这条断言,
# 把默认值改成 False 一样能全绿(变异实测:第一版就没测出来)。
_r2d = os.path.join(W, "r_pv_default")
mk_skill(os.path.join(_r2d, "skills", "dp"), "default-peek", "默认值探针")
git_repo(_r2d)
_dres = _call(_r2d)                       # 刻意不传 dry_run
ck("默认 dry_run=True:不传参数只预览,绝不默认落盘",
   _dres.get("stage") == "preview"
   and not os.path.exists(os.path.join(SKILLS, "default-peek")), repr(_dres)[:240])

_res2 = _call(_r2, dry_run=False)
ck("dry_run=False 真落盘", os.path.isfile(os.path.join(SKILLS, "peek", "SKILL.md")),
   repr(_res2)[:240])
ck("落盘后 stage=installed", _res2.get("stage") == "installed", repr(_res2)[:240])
_res3 = _call(_r2, dry_run=False)
ck("已存在 → ok=False 且绝不覆盖(工具不给 force)",
   not _res3.get("ok") and "已经存在" in (_res3.get("text") or ""), repr(_res3)[:240])

_r2m = os.path.join(W, "r_pv_multi")
mk_skill(os.path.join(_r2m, "skills", "m1"), "m-one", "多技能一")
mk_skill(os.path.join(_r2m, "skills", "m2"), "m-two", "多技能二")
git_repo(_r2m)
_mres = _call(_r2m, dry_run=True)
ck("多技能来源不给 skills → 明确报错并列候选(不猜)",
   not _mres.get("ok") and "m1" in (_mres.get("text") or ""), repr(_mres)[:300])
# 注意 `skills` 收的是**目录标签**(m1),不是 frontmatter 的 name(m-one) ——
# 与 CLI 的 `--skill` 同一口径;预览里显示出来的才是安装名 m-one。
_sres = _call(_r2m, skills=["m1"], dry_run=True)
ck("多技能来源 + skills 指定 → 只预览那一个(标签选、安装名展示)",
   _sres.get("ok") and "m-one" in (_sres.get("text") or "")
   and "m-two" not in (_sres.get("text") or ""), repr(_sres)[:300])

print("=== 3. skill_tool.run: 模型可调的工具层 ===")
# 这一层**不能用硬墙兜底**:H14/H5/P1-P2 都只在 run_shell_command 与文件工具里跑,
# 工具路线是绕过它们的。所以授权、确认、审计必须由工具自己保证。
try:
    from wchat_py import skill_tool as ST  # noqa: E402
except ImportError:
    ST = None

from wchat_py.skill import read_skill as _read_skill  # noqa: E402

_r3 = os.path.join(W, "r_tool")
mk_skill(os.path.join(_r3, "skills", "toolone"), "tool-one", "工具层技能")
git_repo(_r3)
_r3b = os.path.join(W, "r_tool_b")
mk_skill(os.path.join(_r3b, "skills", "tooltwo"), "tool-two", "工具层技能二")
git_repo(_r3b)

_audit = os.path.join(W, "audit.log")
_ENVKEYS = ("AUTO_MODE", "WCHAT_ALLOW_SKILL_INSTALL", "AUTO_AUDIT_LOG",
            "AUTO_MAX_INSTALLS", "WCHAT_AUTO_ASSUME_YES")
_keep = {k: os.environ.get(k) for k in _ENVKEYS}


def _env(**kw):
    for k, v in kw.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def _audit_rows(path):
    try:
        with open(path, encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]
    except (OSError, ValueError):
        return []


def _run_tool(args):
    if ST is None:
        return "EXC ImportError: skill_tool 模块不存在"
    try:
        return ST.run(args) or ""
    except Exception as _e:                      # noqa: BLE001
        return "EXC %s: %s" % (type(_e).__name__, _e)


try:
    # 3.1 auto 档未点名 → 拒,且**不落盘**,且留审计
    _env(AUTO_MODE="sandbox", WCHAT_ALLOW_SKILL_INSTALL=None, AUTO_AUDIT_LOG=_audit)
    _o = _run_tool({"action": "install", "source": _r3, "dry_run": False})
    ck("auto 档未点名 → 拒绝落盘", "未授权" in _o or "拒绝" in _o, _o[:220])
    ck("被拒时目录没被创建", not os.path.exists(os.path.join(SKILLS, "tool-one")))
    ck("被拒也留审计(verdict=auto_deny)",
       any(r.get("kind") == "skill" and r.get("verdict") == "auto_deny"
           for r in _audit_rows(_audit)), repr(_audit_rows(_audit))[:300])

    # 3.2 auto 档点名同来源 → 装成,审计 auto_allow
    _env(AUTO_MODE="sandbox", WCHAT_ALLOW_SKILL_INSTALL=_r3, AUTO_AUDIT_LOG=_audit)
    _o = _run_tool({"action": "install", "source": _r3, "dry_run": False})
    ck("auto 档点名同来源 → 装成", os.path.isfile(os.path.join(SKILLS, "tool-one", "SKILL.md")),
       _o[:260])
    ck("成功也留审计(verdict=auto_allow)",
       any(r.get("kind") == "skill" and r.get("verdict") == "auto_allow"
           for r in _audit_rows(_audit)))
    ck("装完 read_skill 立刻能读(不等下次会话)",
       _read_skill("tool-one", SKILLS, "30000", "1")["status"].startswith(" 已读取技能"))

    # 3.3 点名了 A,却要装 B → 拒(名单不能顺带放行别的来源)
    _env(AUTO_MODE="sandbox", WCHAT_ALLOW_SKILL_INSTALL=_r3, AUTO_AUDIT_LOG=_audit)
    _o = _run_tool({"action": "install", "source": _r3b, "dry_run": False})
    ck("点名 A 来源时装 B → 拒", not os.path.exists(os.path.join(SKILLS, "tool-two")), _o[:220])

    # 3.4 通配 * 全开
    _env(AUTO_MODE="sandbox", WCHAT_ALLOW_SKILL_INSTALL="*", AUTO_AUDIT_LOG=_audit)
    _o = _run_tool({"action": "install", "source": _r3b, "dry_run": False})
    ck("授权为 *(全开) → 任意来源可装",
       os.path.isfile(os.path.join(SKILLS, "tool-two", "SKILL.md")), _o[:240])

    # 3.5 非 auto + 非交互 → fail-closed(绝不因为没人回答就装进去)
    # ⚠ 必须**显式模拟非 tty**:闸门可能在有终端的 shell 里跑(run_gates),那时
    # `sys.stdin.isatty()` 为真 → 真的弹确认框等人输入 → 整道闸门挂死。
    # (本闸门第一次接进 run_gates 时就是这么超时的。)
    _env(AUTO_MODE=None, WCHAT_ALLOW_SKILL_INSTALL=None, AUTO_AUDIT_LOG=_audit)
    _r3c = os.path.join(W, "r_tool_c")
    mk_skill(os.path.join(_r3c, "skills", "toolthree"), "tool-three", "非交互探针")
    git_repo(_r3c)

    class _NotTty(io.StringIO):
        def isatty(self):
            return False

    _orig_stdin = sys.stdin
    sys.stdin = _NotTty()
    try:
        _o = _run_tool({"action": "install", "source": _r3c, "dry_run": False})
    finally:
        sys.stdin = _orig_stdin
    ck("非交互(无 tty)未授权 → 拒,不落盘",
       not os.path.exists(os.path.join(SKILLS, "tool-three")), _o[:220])
    ck("非交互拒绝也留审计(verdict=no_tty 或 human_no)",
       any(r.get("kind") == "skill"
           and r.get("verdict") in ("no_tty", "human_no") for r in _audit_rows(_audit)),
       repr(_audit_rows(_audit)[-3:])[:300])

    # 3.6 默认 dry_run=true:模型不显式说 false 就绝不落盘
    _env(AUTO_MODE="sandbox", WCHAT_ALLOW_SKILL_INSTALL="*", AUTO_AUDIT_LOG=_audit)
    _r3d = os.path.join(W, "r_tool_d")
    mk_skill(os.path.join(_r3d, "skills", "toolfour"), "tool-four", "默认预览探针")
    git_repo(_r3d)
    _o = _run_tool({"action": "install", "source": _r3d})
    ck("不传 dry_run → 只预览,绝不落盘",
       not os.path.exists(os.path.join(SKILLS, "tool-four")) and "来源" in _o, _o[:200])

    # 3.7 已存在 → 拒,且不覆盖
    _p1 = os.path.join(SKILLS, "tool-one", "SKILL.md")
    _before = open(_p1, encoding="utf-8").read() if os.path.isfile(_p1) else ""
    _o = _run_tool({"action": "install", "source": _r3, "dry_run": False})
    ck("已存在 → 拒且内容一个字没变",
       bool(_before) and open(_p1, encoding="utf-8").read() == _before, _o[:220])

    # 3.8 被拒文案必须**堵住绕路**(否则模型转头去 shell 白烧两轮)
    _env(AUTO_MODE="sandbox", WCHAT_ALLOW_SKILL_INSTALL=None, AUTO_AUDIT_LOG=_audit)
    _o = _run_tool({"action": "install", "source": _r3, "dry_run": False})
    ck("拒绝文案指出 --allow-skill-install 且明说别用 shell 绕",
       "--allow-skill-install" in _o and "run_shell_command" in _o, _o[:400])

    # 3.9 配额:超过 AUTO_MAX_INSTALLS 就拒
    _env(AUTO_MODE="sandbox", WCHAT_ALLOW_SKILL_INSTALL="*", AUTO_AUDIT_LOG=_audit,
         AUTO_MAX_INSTALLS="1")
    ST.reset_quota() if hasattr(ST, "reset_quota") else None
    _r3e = os.path.join(W, "r_tool_e")
    mk_skill(os.path.join(_r3e, "skills", "toolfive"), "tool-five", "配额探针一")
    git_repo(_r3e)
    _r3f = os.path.join(W, "r_tool_f")
    mk_skill(os.path.join(_r3f, "skills", "toolsix"), "tool-six", "配额探针二")
    git_repo(_r3f)
    _run_tool({"action": "install", "source": _r3e, "dry_run": False})
    _o = _run_tool({"action": "install", "source": _r3f, "dry_run": False})
    ck("配额用尽(上限 1,第二次)→ 拒",
       not os.path.exists(os.path.join(SKILLS, "tool-six")), _o[:240])

    # 3.10 落盘路径必须在自己家门口(逃逸防护,工具层再断言一次)
    _env(AUTO_MODE="sandbox", WCHAT_ALLOW_SKILL_INSTALL="*", AUTO_AUDIT_LOG=_audit,
         AUTO_MAX_INSTALLS="5")
    _o = _run_tool({"action": "install", "source": _r3e, "dry_run": False})
    _dest = os.path.realpath(os.path.join(SKILLS, "tool-five"))
    ck("落盘落在 SKILLS 目录内", _dest.startswith(os.path.realpath(SKILLS) + os.sep), _dest)
finally:
    _env(**_keep)

print("=== 4. 改名 skill + 多动作(install/update/remove/list/info) ===")
# `skill_install` 只能装;要删除/更新就得再加两个工具 —— 而工具定义在请求体
# **最前面**,多一个就多一份常驻 token。所以收成一个工具 + action 枚举
# (借鉴 mcp_admin 的形状:只读优先、写操作带门)。
import json as _json4  # noqa: E402

s4 = json.load(open(os.path.join(REPO, "wchat_py", "tools_spec.json"), encoding="utf-8"))
_names = [(t.get("function") or {}).get("name") for t in s4]
ck("工具名已改成 skill(不再有 skill_install)",
   "skill" in _names and "skill_install" not in _names, repr([n for n in _names if "skill" in str(n)]))
_spec4 = [t for t in s4 if (t.get("function") or {}).get("name") == "skill"]
_actions = []
if _spec4:
    _actions = (((_spec4[0]["function"].get("parameters") or {}).get("properties") or {})
                .get("action") or {}).get("enum") or []
ck("action 枚举含 install/update/remove/list/info",
   set(_actions) == {"install", "update", "remove", "list", "info"}, repr(_actions))
ck("action 是必填(不能让模型漏传变成默认 install)",
   "action" in ((_spec4[0]["function"].get("parameters") or {}).get("required") or [])
   if _spec4 else False)
ck("工具描述是静态的(不含任何会话状态,否则每次请求都废前缀缓存)",
   _spec4 and not any(x in (_spec4[0]["function"].get("description") or "")
                      for x in ("已列", "当前有", "本次会话可用", "个技能可用")))


def _st4():
    try:
        from wchat_py import skill_tool as _m
        return _m
    except ImportError:
        return None


S4 = _st4()


def _run4(args):
    if S4 is None:
        return "EXC ImportError: skill_tool 不存在"
    try:
        return S4.run(args) or ""
    except Exception as _e:                      # noqa: BLE001
        return "EXC %s: %s" % (type(_e).__name__, _e)


def _hook(answer):
    """模拟"人在弹窗里回答"(TUI 的确认钩子)。answer=True/False。"""
    from wchat_py import render as _r
    _r._CONFIRM_HOOK[0] = (lambda *a, **k: answer)


def _unhook():
    from wchat_py import render as _r
    _r._CONFIRM_HOOK[0] = None


# 4.1 list:只读,**不需要任何授权**
_env(AUTO_MODE="sandbox", WCHAT_ALLOW_SKILL_INSTALL=None,
     WCHAT_ALLOW_SKILL_REMOVE=None, AUTO_AUDIT_LOG=_audit)
_o = _run4({"action": "list"})
ck("list 不需授权即可用(只读)", "tool-one" in _o and "EXC" not in _o, _o[:260])
ck("list 标出哪些是第三方装的(有 .source.json)",
   "第三方" in _o or "装的" in _o, _o[:300])

# 4.2 info:单个技能详情
_o = _run4({"action": "info", "skill": "tool-one"})
ck("info 给出该技能的来源与文件数", "来源" in _o and "tool-one" in _o, _o[:300])
_o = _run4({"action": "info", "skill": "no-such-skill"})
ck("info 不存在的技能 → 明确报错(不静默)", "不存在" in _o or "没有" in _o, _o[:200])

# 4.3 remove:默认关(要单开的 --allow-skill-remove)
_env(AUTO_MODE="sandbox", WCHAT_ALLOW_SKILL_INSTALL="*",
     WCHAT_ALLOW_SKILL_REMOVE=None, AUTO_AUDIT_LOG=_audit)
_o = _run4({"action": "remove", "skill": "tool-one"})
ck("remove 未授权(只给了 install 授权)→ 拒",
   os.path.isdir(os.path.join(SKILLS, "tool-one")) and "未授权" in _o, _o[:240])
ck("install 授权不隐含 remove 权限(两个面分开)",
   "allow-skill-remove" in _o, _o[:300])

# 4.4 remove 授权后:移进 .trash,不真删
_env(AUTO_MODE="sandbox", WCHAT_ALLOW_SKILL_INSTALL=None,
     WCHAT_ALLOW_SKILL_REMOVE="*", AUTO_AUDIT_LOG=_audit)
_o = _run4({"action": "remove", "skill": "tool-one"})
_trash4 = os.path.join(SKILLS, ".trash")
_trashed = [d for d in (os.listdir(_trash4) if os.path.isdir(_trash4) else [])
            if d.startswith("tool-one-")]
ck("授权后 remove 生效(目录已移走)",
   not os.path.isdir(os.path.join(SKILLS, "tool-one")), _o[:240])
ck("remove 只是移进 .trash(内容还在,可恢复)",
   len(_trashed) == 1 and os.path.isfile(os.path.join(_trash4, _trashed[0], "SKILL.md")),
   repr(_trashed))
ck("remove 返回里给出恢复办法", ".trash" in _o or "恢复" in _o, _o[:260])
ck("remove 留审计", any(r.get("kind", "").startswith("skill")
                     and r.get("action") == "remove" for r in _audit_rows(_audit)),
   repr(_audit_rows(_audit)[-2:])[:300])

# 4.5 remove 拒动**随包/手写**技能(没有 .source.json 的一律不许模型删)
_env(AUTO_MODE="sandbox", WCHAT_ALLOW_SKILL_REMOVE="*", AUTO_AUDIT_LOG=_audit)
os.makedirs(os.path.join(SKILLS, "handmade-skill"), exist_ok=True)
open(os.path.join(SKILLS, "handmade-skill", "SKILL.md"), "w", encoding="utf-8").write(
    "---\nname: handmade-skill\ndescription: 人手写的\n---\n\n正文\n")
_o = _run4({"action": "remove", "skill": "handmade-skill"})
ck("remove 拒绝删没有 .source.json 的技能(随包/手写)",
   os.path.isdir(os.path.join(SKILLS, "handmade-skill")) and "第三方" in _o, _o[:300])

# 4.6 update:来源没变 → 用 .source.json 的 source 重拉
_r4 = os.path.join(W, "r_upd")
mk_skill(os.path.join(_r4, "skills", "up"), "up-one", "更新前")
git_repo(_r4)
_env(AUTO_MODE="sandbox", WCHAT_ALLOW_SKILL_INSTALL="*", AUTO_AUDIT_LOG=_audit)
_run4({"action": "install", "source": _r4, "dry_run": False})
ck("update 前置:先装好", os.path.isfile(os.path.join(SKILLS, "up-one", "SKILL.md")))
# 改来源再 update
open(os.path.join(_r4, "skills", "up", "SKILL.md"), "w", encoding="utf-8").write(
    "---\nname: up-one\ndescription: 更新后\n---\n\n新正文\n")
subprocess.run(["git", "-C", _r4, "add", "-A"], check=True)
subprocess.run(["git", "-C", _r4, "-c", "user.email=a@b", "-c", "user.name=a",
                "commit", "-qm", "v2"], check=True)
_o = _run4({"action": "update", "skill": "up-one"})
ck("update 用 .source.json 记的来源重拉并覆盖",
   "更新后" in open(os.path.join(SKILLS, "up-one", "SKILL.md"), encoding="utf-8").read(),
   _o[:300])
ck("update 把旧版备份成 .bak-*(不静默丢弃)",
   any(d.startswith(".bak-up-one-") for d in os.listdir(SKILLS)), _o[:300])
ck("update 留审计", any(r.get("action") == "update" for r in _audit_rows(_audit)))

# 4.7 update 遇**本地改动** → 把口子留给用户选(不是直接拒,也不是静默覆盖)
_p7 = os.path.join(SKILLS, "up-one", "SKILL.md")
with open(_p7, "a", encoding="utf-8") as f:
    f.write("\n我自己加的一行\n")
open(os.path.join(_r4, "skills", "up", "SKILL.md"), "w", encoding="utf-8").write(
    "---\nname: up-one\ndescription: 第三版\n---\n\n第三版正文\n")
subprocess.run(["git", "-C", _r4, "add", "-A"], check=True)
subprocess.run(["git", "-C", _r4, "-c", "user.email=a@b", "-c", "user.name=a",
                "commit", "-qm", "v3"], check=True)
_hook(False)                                  # 人在弹窗里选"不覆盖"
try:
    _o = _run4({"action": "update", "skill": "up-one"})
finally:
    _unhook()
ck("有本地改动时 update 先问人(不是静默覆盖)",
   "本地" in _o or "改" in _o, _o[:400])
ck("人选择不覆盖 → 本地改动一个字没丢",
   "我自己加的一行" in open(_p7, encoding="utf-8").read(), "被覆盖了!")
_hook(True)                                   # 人选择"覆盖"
try:
    _o = _run4({"action": "update", "skill": "up-one"})
finally:
    _unhook()
ck("人选择覆盖 → 真的更新到新版",
   "第三版" in open(_p7, encoding="utf-8").read(), _o[:300])

print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
shutil.rmtree(W, ignore_errors=True)
shutil.rmtree(_d, ignore_errors=True)
sys.exit(0 if F == 0 else 1)