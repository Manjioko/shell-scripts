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

print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
shutil.rmtree(W, ignore_errors=True)
shutil.rmtree(_d, ignore_errors=True)
sys.exit(0 if F == 0 else 1)