#!/usr/bin/env python3
"""技能作用域(项目级 vs 全局级)闸门。

覆盖:
  0. 项目归属与 memory 共用一把钥匙(最近 git 根;同名不同仓分开,子目录共用)
  1. 分层注入:项目+全局合并、同名项目覆盖全局、作用域标记、项目优先 budget/max_inject
  2. read_skill_scoped:项目→全局解析、返回作用域、路径白名单
  3. 统计隔离:project_counts[project_key] 与 counts(全局) 分开;别的项目不污染
  4. CLI: `wchat skills add --project` / 列表两段 / `remove --project` 进项目 .trash
  5. skill 工具:install/list/info/remove 的 scope 行为 + 审计带 scope
  6. /skill:缺省仓库内=项目、仓库外=全局;可显式 project/global;save_user_skill
  7. 兼容:显式 skills_dir 的单目录注入/读取格式不变

全离线(临时 CT_HOME / WORK_ROOT / 本地 git 夹具),不碰真实 ~/.ct。
用法: python3 tests/skill_scope_test.py
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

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


W = tempfile.mkdtemp(prefix="skill_scope_gate_")
os.environ["CT_HOME"] = os.path.join(W, "ct")
os.environ["HOME"] = os.path.join(W, "home")
os.environ["WCHAT_NO_SETUP"] = "1"
for _k in ("SKILLS_DIR_DEFAULT", "SKILLS_DIR", "PROJECT_SKILLS_HOME",
           "SKILL_MAX_INJECT", "SKILL_DESC_CHARS", "SKILL_DESC_MAX",
           "SKILL_LIST_BUDGET_TOKENS", "SKILL_STATS_TRUSTED", "SKILL_STATS_MIN_DAYS",
           "SKILLS_DIR_EXTERNAL", "AUTO_MODE", "WCHAT_ALLOW_SKILL_INSTALL",
           "WCHAT_ALLOW_SKILL_REMOVE", "AUTO_AUDIT_LOG", "AUTO_MAX_INSTALLS",
           "WCHAT_AUTO_ASSUME_YES"):
    os.environ.pop(_k, None)

ROOT_A = os.path.join(W, "a", "src")
ROOT_B = os.path.join(W, "b", "src")
ROOT_C = os.path.join(W, "c", "plain")
for _r in (ROOT_A, ROOT_B):
    os.makedirs(os.path.join(_r, ".git"))
os.makedirs(os.path.join(ROOT_A, "sub", "deep"))
os.makedirs(ROOT_C)
os.environ["WORK_ROOT"] = ROOT_A

from wchat_py import project, skill  # noqa: E402

GLOBAL = skill.global_skills_dir()
PROJ_A = skill.project_skills_dir(ROOT_A)
PROJ_B = skill.project_skills_dir(ROOT_B)
print("global=%s\nprojectA=%s" % (GLOBAL, PROJ_A))


def mk(root, name, desc, body="body"):
    d = os.path.join(root, name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: %s\ndescription: %s\n---\n\n%s\n" % (name, desc, body))
    return d


print("=== 0. 项目归属与 memory 共用一把钥匙 ===")
ck("project_key 与 memory.project_key 一致",
   project.project_key(ROOT_A) == __import__("wchat_py.memory", fromlist=["x"]).project_key(ROOT_A))
ck("同名的 a/src 与 b/src 项目键不同",
   skill.project_key(ROOT_A) != skill.project_key(ROOT_B))
ck("仓库子目录归到同一项目、同一项目技能目录",
   skill.project_key(os.path.join(ROOT_A, "sub", "deep")) == skill.project_key(ROOT_A)
   and skill.project_skills_dir(os.path.join(ROOT_A, "sub", "deep")) == PROJ_A)
ck("全局与项目目录不同", os.path.realpath(GLOBAL) != os.path.realpath(PROJ_A))
try:
    skill.normalize_scope("bogus")
    ck("非法 scope 报错", False, "没报错")
except ValueError:
    ck("非法 scope 报错", True)
ck("scope 中文别名可归一", skill.normalize_scope("项目") == "project"
   and skill.normalize_scope("全局") == "global")

# 夹具:全局 3 个候选,项目 A 2 个(其中 shared 与全局同名)
mk(GLOBAL, "global-only", "全局专属技能")
mk(GLOBAL, "shared", "全局版的共享技能", "GLOBAL BODY")
mk(GLOBAL, "global-extra", "全局附加技能")
mk(PROJ_A, "project-only", "项目A专属技能", "PROJECT A BODY")
mk(PROJ_A, "shared", "项目A版共享技能", "PROJECT SHARED BODY")
# 让全局文件更新(若按 mtime 优先会先选全局),证明作用域优先级高于 mtime
_old = time.time() - 10000
for _n in ("project-only", "shared"):
    _p = os.path.join(PROJ_A, _n, "SKILL.md")
    os.utime(_p, (_old, _old))

print("=== 1. 分层注入:合并/覆盖/标记/预算优先级 ===")
rep = skill.injection_report(root=ROOT_A)
txt = rep["text"]
ck("分层注入同时含项目与全局条目",
   "[项目] project-only" in txt and "[项目] shared" in txt
   and "[全局] global-only" in txt, txt[:500])
ck("同名项目覆盖全局(全局版描述/条目不进清单)",
   "项目A版共享技能" in txt and "全局版的共享技能" not in txt
   and "shared: 全局" not in txt, txt[:500])
ck("被覆盖的全局条目记入 shadowed 供诊断",
   any(x.get("name") == "shared" for x in rep.get("shadowed") or []),
   repr(rep.get("shadowed")))
ck("清单计数与作用域统计正确(项目2/全局2)",
   rep["total"] == 4 and rep["scopes"] == {"project": 2, "global": 2},
   repr((rep["total"], rep["scopes"])))
ck("引导语说明 [项目]/[全局] 标记与同名优先级",
   "[项目]" in txt and "[全局]" in txt and "优先覆盖同名" in txt, txt[:400])
# max_inject 截断:项目优先,即使全局 mtime 更新
rep2 = skill.injection_report(root=ROOT_A, max_inject="2")
ck("SKILL_MAX_INJECT 截断时项目技能优先(全局 mtime 更新也挤不掉项目)",
   rep2["total"] == 2 and "project-only" in rep2["text"]
   and "shared" in rep2["text"] and "- [全局] global-only" not in rep2["text"]
   and "已列 2 个" in rep2["text"]
   and any(x == "global-only" for x in (rep2.get("limit_omitted") or []))
   and "SKILL_MAX_INJECT" in rep2["text"], rep2["text"][:500])
# 预算紧张:项目条目先保住描述,全局条目先降级/省略
rep3 = skill.injection_report(root=ROOT_A, max_inject="15")
_used_one = rep3["used"]
os.environ["SKILL_LIST_BUDGET_TOKENS"] = str(max(1, _used_one - 5))
rep4 = skill.injection_report(root=ROOT_A, max_inject="15")
os.environ.pop("SKILL_LIST_BUDGET_TOKENS", None)
ck("预算紧张时先牺牲全局条目(项目描述保住)",
   "项目A版共享技能" in rep4["text"] and "项目A专属技能" in rep4["text"]
   and (rep4["degraded"] or rep4["dropped"])
   and all(n not in ("project-only", "shared") for n in rep4["degraded"])
   and all(n not in ("project-only", "shared") for n in rep4["dropped"]),
   repr((rep4["degraded"], rep4["dropped"], rep4["text"][:300])))
# 没有项目技能的项目只看到全局(不残留项目 A 的 shared)
repC = skill.injection_report(root=ROOT_C)
ck("无项目技能的项目只注入全局且全局 shared 恢复出现",
   "- [项目] " not in repC["text"] and "[全局] shared" in repC["text"]
   and "全局版的共享技能" in repC["text"], repC["text"][:400])
# WORK_ROOT 切到 B:不应看到 A 的项目技能
os.environ["WORK_ROOT"] = ROOT_B
repB = skill.injection_report()
ck("切换 WORK_ROOT 后不残留项目 A 的技能", "project-only" not in repB["text"]
   and "项目A专属技能" not in repB["text"], repB["text"][:300])
os.environ["WORK_ROOT"] = ROOT_A

print("=== 2. read_skill_scoped:项目→全局解析 ===")
r1 = skill.read_skill_scoped("project-only", root=ROOT_A)
ck("项目技能命中项目目录并标作用域",
   r1.get("scope") == "project" and "PROJECT A BODY" in r1["content"]
   and "作用域: 项目" in r1["content"]
   and os.path.join(PROJ_A, "project-only") in r1["content"]
   and "已读取技能" in r1["status"], r1["content"][:240])
r2 = skill.read_skill_scoped("global-only", root=ROOT_A)
ck("全局技能从全局目录读到",
   r2.get("scope") == "global" and "作用域: 全局" in r2["content"]
   and os.path.join(GLOBAL, "global-only") in r2["content"], r2["content"][:200])
r3 = skill.read_skill_scoped("shared", root=ROOT_A)
ck("同名 read_skill 取项目版本",
   r3.get("scope") == "project" and "PROJECT SHARED BODY" in r3["content"]
   and "GLOBAL BODY" not in r3["content"], r3["content"][:200])
r4 = skill.read_skill_scoped("project-only", root=ROOT_B)
ck("别的项目读不到 A 的项目技能,报错列出查过的目录",
   "错误:技能不存在" in r4["content"] and "已查" in r4["content"]
   and "project-only" in r4["status"], r4["content"][:260])
r5 = skill.read_skill_scoped("a/b", root=ROOT_A)
ck("非法名仍被白名单拒绝", "非法技能名" in r5["content"], r5["content"][:120])
# toolrun 分派走 scoped
import wchat_py.toolrun as TR  # noqa: E402
out = TR._run_tool("read_skill", json.dumps({"name": "project-only"}))
ck("toolrun read_skill 已接项目→全局 scoped 读取",
   "PROJECT A BODY" in out and "作用域: 项目" in out, out[:200])

print("=== 3. 统计隔离:项目计数与全局计数分开 ===")
meta = skill.read_stats_meta()
_pkA = skill.project_key(ROOT_A)
_ck = (meta.get("project_counts") or {}).get(_pkA, {})
ck("读项目技能记到 project_counts[project_key]",
   _ck.get("project-only") == 2 and _ck.get("shared") == 1, repr(meta))
ck("读全局技能记到全局 counts",
   meta["counts"].get("global-only") == 1 and "project-only" not in meta["counts"],
   repr(meta["counts"]))
_gA, _pA = skill.read_counts_scoped(ROOT_A)
_gB, _pB = skill.read_counts_scoped(ROOT_B)
ck("换项目读计数互不污染",
   _pA.get("project-only") == 2 and _pB == {}, repr((_pA, _pB)))
ck("read_stats_meta 保留旧字段 since/counts/trusted",
   all(k in meta for k in ("since", "counts", "trusted")))

print("=== 4. CLI:wchat skills add --project / 列表两段 / remove --project ===")
from wchat_py import seed as SEED  # noqa: E402


def _git_repo(path):
    subprocess.run(["git", "init", "-q", path], check=True)
    subprocess.run(["git", "-C", path, "add", "-A"], check=True)
    subprocess.run(["git", "-C", path, "-c", "user.email=a@b", "-c", "user.name=a",
                    "commit", "-qm", "init"], check=True)
    return path


SRC_CLI = _git_repo(mk(os.path.join(W, "src_cli"), "cli-proj", "CLI 项目技能"))


def run_seed(*argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = SEED.cmd_skills(list(argv))
    return rc, buf.getvalue()


rc, out = run_seed("add", SRC_CLI, "--project", "--yes")
_dest_cli = os.path.join(PROJ_A, "cli-proj")
ck("CLI add --project 成功且落项目目录",
   rc == 0 and os.path.isfile(os.path.join(_dest_cli, "SKILL.md"))
   and not os.path.exists(os.path.join(GLOBAL, "cli-proj")), out[-300:])
_meta_cli = json.load(open(os.path.join(_dest_cli, ".source.json"), encoding="utf-8"))
ck("项目技能 .source.json 记录 scope=project 与 project_key",
   _meta_cli.get("scope") == "project"
   and _meta_cli.get("project_key") == skill.project_key(ROOT_A), repr(_meta_cli)[:260])
rc, out = run_seed()
ck("wchat skills 列表分项目/全局并标出来源",
   "项目技能" in out and "全局技能" in out and "cli-proj" in out
   and "global-only" in out, out[:500])
rc, out = run_seed("remove", "cli-proj", "--global")
ck("删全局找不到项目技能时提示加 --project(不误删项目)",
   rc != 0 and "--project" in out
   and os.path.isdir(_dest_cli), out[-260:])
rc, out = run_seed("remove", "cli-proj", "--project")
_top_trash = os.path.join(PROJ_A, ".trash")
_tr = [d for d in (os.listdir(_top_trash) if os.path.isdir(_top_trash) else [])
       if d.startswith("cli-proj-")]
ck("CLI remove --project 移进项目 .trash(可恢复),不碰全局",
   rc == 0 and not os.path.exists(_dest_cli) and len(_tr) == 1
   and os.path.isfile(os.path.join(_top_trash, _tr[0], "SKILL.md")), out[-240:])
# --dry-run --project 不落盘且预览标出作用域路径
SRC_DRY = _git_repo(mk(os.path.join(W, "src_dry"), "dry-proj", "预览项目技能"))
rc, out = run_seed("add", SRC_DRY, "--project", "--dry-run")
ck("CLI add --project --dry-run 显示作用域路径且不落盘",
   rc == 0 and "作用域: 项目" in out and PROJ_A in out
   and not os.path.exists(os.path.join(PROJ_A, "dry-proj")), out[-400:])

print("=== 5. skill 工具:scope 安装/列表/详情/删除 + 审计 ===")
from wchat_py import skill_tool as ST  # noqa: E402
from wchat_py import render as RENDER  # noqa: E402

AUDIT = os.path.join(W, "audit.log")
os.environ["AUTO_MODE"] = "sandbox"
os.environ["WCHAT_ALLOW_SKILL_INSTALL"] = "*"
os.environ["WCHAT_ALLOW_SKILL_REMOVE"] = "*"
os.environ["AUTO_AUDIT_LOG"] = AUDIT
os.environ["AUTO_MAX_INSTALLS"] = "5"
ST.reset_quota()


def audit_rows():
    try:
        with open(AUDIT, encoding="utf-8") as fh:
            return [json.loads(x) for x in fh if x.strip()]
    except (OSError, ValueError):
        return []


SRC_TOOL = _git_repo(mk(os.path.join(W, "src_tool"), "tool-proj", "工具层项目技能"))
_o = ST.run({"action": "install", "source": SRC_TOOL, "dry_run": True, "scope": "project"})
ck("工具 install 默认预览并显示项目作用域路径",
   "作用域: 项目" in _o and PROJ_A in _o
   and not os.path.exists(os.path.join(PROJ_A, "tool-proj")), _o[:400])
_o = ST.run({"action": "install", "source": SRC_TOOL, "dry_run": False, "scope": "project"})
ck("工具 install scope=project 落项目目录",
   os.path.isfile(os.path.join(PROJ_A, "tool-proj", "SKILL.md"))
   and not os.path.exists(os.path.join(GLOBAL, "tool-proj")), _o[:300])
_rows = audit_rows()
ck("安装审计带 scope=project 与 project 键",
   any(r.get("action") == "install" and r.get("scope") == "project"
       and r.get("project") == skill.project_key(ROOT_A) for r in _rows),
   repr(_rows[-2:])[:300])
_o = ST.run({"action": "list"})
ck("工具 list 同时列项目/全局并标 [项目]/[全局]",
   "[项目]" in _o and "[全局]" in _o and "tool-proj" in _o and "global-only" in _o,
   _o[:500])
_o = ST.run({"action": "info", "skill": "tool-proj"})
ck("工具 info 省略 scope 时先找项目",
   "作用域: 项目" in _o and "tool-proj" in _o and "来源" in _o, _o[:300])
_o = ST.run({"action": "remove", "skill": "tool-proj"})
ck("工具 remove 省略 scope 时解析到项目并移进项目 .trash",
   not os.path.exists(os.path.join(PROJ_A, "tool-proj"))
   and any(r.get("action") == "remove" and r.get("scope") == "project" for r in audit_rows()),
   _o[:300])
ck("remove 项目技能不碰全局同名之外的全局技能", os.path.isdir(os.path.join(GLOBAL, "global-only")))
_o = ST.run({"action": "list", "scope": "bogus"})
ck("工具 scope 非法值明确报错", _o.startswith("错误") and "scope" in _o, _o[:160])
# install 不传 scope 仍默认 global(兼容旧行为)
SRC_TOOLG = _git_repo(mk(os.path.join(W, "src_toolg"), "tool-global", "工具层全局技能"))
_o = ST.run({"action": "install", "source": SRC_TOOLG, "dry_run": False})
ck("工具 install 省略 scope 默认仍装全局",
   os.path.isfile(os.path.join(GLOBAL, "tool-global", "SKILL.md"))
   and not os.path.exists(os.path.join(PROJ_A, "tool-global")), _o[:240])
ck("全局安装审计 scope=global",
   any(r.get("action") == "install" and r.get("scope") == "global" for r in audit_rows()))

print("=== 6. /skill:默认作用域、显式参数与落盘 ===")
from wchat_py.cmdline import classify  # noqa: E402
from wchat_py import repl as REPL  # noqa: E402
from wchat_py.session import Session  # noqa: E402

ck("classify /skill 仍无参",
   classify("/skill") == ("skill_save", "") and classify("-skill") == ("skill_save", ""))
ck("classify /skill project|global|project= 带作用域参数",
   classify("/skill project") == ("skill_save", "project")
   and classify("/skill global") == ("skill_save", "global")
   and classify("/skill=project") == ("skill_save", "project")
   and classify("-skill=global") == ("skill_save", "global"))
ck("仓库内默认项目级,仓库外默认全局",
   REPL._skill_save_scope("") == "project" and REPL._skill_save_scope(None) == "project")
os.environ["WORK_ROOT"] = ROOT_C
ck("非 git 工作根默认全局", REPL._skill_save_scope("") == "global")
ck("显式参数覆盖默认",
   REPL._skill_save_scope("global") == "global"
   and REPL._skill_save_scope("project") == "project")
os.environ["WORK_ROOT"] = ROOT_A
# 直接测 save_user_skill 路径 + /skill 全链路写项目
_p1 = skill.save_user_skill("user-proj", "用户项目技能", "user body",
                            scope="project", root=ROOT_A)
_p2 = skill.save_user_skill("user-glob", "用户全局技能", "user glob",
                            scope="global", root=ROOT_A)
ck("save_user_skill 写项目目录 / 全局目录",
   os.path.realpath(_p1) == os.path.realpath(os.path.join(PROJ_A, "user-proj", "SKILL.md"))
   and os.path.realpath(_p2) == os.path.realpath(os.path.join(GLOBAL, "user-glob", "SKILL.md")),
   "%r / %r" % (_p1, _p2))


class _NotTty(io.StringIO):
    def isatty(self):
        return False


_orig_stdin = sys.stdin
_orig_draft = None
try:
    from wchat_py import cli as CLI
    _orig_draft = CLI._skill_draft
    CLI._skill_draft = lambda conv: {"name": "extracted-x",
                                     "description": "提炼技能",
                                     "body": "步骤正文"}
    sys.stdin = _NotTty()
    _sess = Session()
    _sess.messages_json = json.dumps([
        {"role": "system", "content": "s"},
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "a"},
    ], ensure_ascii=False)
    _buf = io.StringIO()
    with contextlib.redirect_stdout(_buf):
        REPL._default_meta("skill_save", "", session=_sess)
    _saved = os.path.join(PROJ_A, "extracted-x", "SKILL.md")
    ck("/skill 在仓库内缺省保存到项目技能",
       os.path.isfile(_saved) and "作用域" in _buf.getvalue() and "项目 →" in _buf.getvalue()
       and not os.path.exists(os.path.join(GLOBAL, "extracted-x")),
       _buf.getvalue()[-300:])
    _buf2 = io.StringIO()
    with contextlib.redirect_stdout(_buf2):
        REPL._default_meta("skill_save", "global", session=_sess)
    _savedg = os.path.join(GLOBAL, "extracted-x", "SKILL.md")
    ck("/skill global 显式保存到全局",
       os.path.isfile(_savedg) and "作用域" in _buf2.getvalue() and "全局 →" in _buf2.getvalue(),
       _buf2.getvalue()[-260:])
finally:
    sys.stdin = _orig_stdin
    if _orig_draft is not None:
        CLI._skill_draft = _orig_draft

print("=== 7. 兼容:显式 skills_dir 单目录模式不变 ===")
_leg = skill.injection_report(GLOBAL, max_inject="15", desc_max="1024", external="0")
ck("显式单目录注入不带作用域标签(旧格式兼容)",
   "- global-only: 全局专属技能" in _leg["text"] and "[项目]" not in _leg["text"]
   and "[全局]" not in _leg["text"], _leg["text"][:240])
_rl = skill.read_skill("global-only", GLOBAL, "20000", "0")
ck("显式 read_skill 兼容入口能读",
   _rl["status"].startswith(" 已读取技能") and "GLOBAL" not in _rl["content"])
ck("read_skill 输出仍包含技能目录",
   os.path.join(GLOBAL, "global-only") in _rl["content"], _rl["content"][:160])

print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
shutil.rmtree(W, ignore_errors=True)
sys.exit(0 if F == 0 else 1)
