#!/usr/bin/env python3
"""skill / memory review 修复闸门(docs/skill-memory-review-fixes.md)。

覆盖上一轮 review 的 P1/P2:
  1. memory append 带 topic 不再误更新/覆盖旧条目;显式 topic 冲突 fail-closed;
     update 改标题撞其他条目被拒。
  2. memory rewrite 含凭据被拒且不写盘;正常 rewrite 仍可用。
  3. skill CRLF / YAML >- / 引号 frontmatter 安装校验与运行时解析一致且可注入。
  4. skill update 保留 ref/subdir/excludes;安装 meta 记录 excludes。
  5. 损坏/空 .source.json 时 update/remove/info fail-closed;list 标明。
  6. SKILL_MAX_INJECT 截断显式可见(报告/注入/启动 stderr//u 显示真实安装数)。
  7. skill 注入有外部内容边界(全局 system 统一声明,read_skill 不重复);save_user_skill 拒路径穿越/符号链接;
     read_skill 不再输出字面 \\n\\n。
  8. CLI 文案与新截断语义一致;SKILL_DESC_MAX 弃用提示只打一次。
  9. skill/memory 统计加锁且 memory 按项目隔离;prune move 失败不误报。
 10. AUTO_MODE/WCHAT_AUTO_MODE 双识别;.trash 撞名加序号。

全离线(临时 CT_HOME/HOME/WORK_ROOT,不联网、不碰真实 ~/.ct)。
"""
import contextlib
import datetime as _real_dt
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import types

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
        print("  FAIL %s%s" % (name, (": " + str(detail)) if detail else ""))


W = tempfile.mkdtemp(prefix="skill_mem_review_")
os.environ["CT_HOME"] = os.path.join(W, "ct")
os.environ["HOME"] = os.path.join(W, "home")
os.environ["WCHAT_NO_SETUP"] = "1"
os.makedirs(os.environ["HOME"], exist_ok=True)
os.environ["WORK_ROOT"] = os.path.join(W, "proj", "a")
os.makedirs(os.path.join(os.environ["WORK_ROOT"], ".git"), exist_ok=True)
for _k in list(os.environ):
    if (_k.startswith("SKILL") or _k.startswith("MEMORY_")
            or _k.startswith("AUTO_") or _k.startswith("WCHAT_ALLOW")
            or _k in ("WCHAT_AUTO_MODE", "AUTO_MODE")):
        os.environ.pop(_k, None)

from wchat_py import memory as M  # noqa: E402
from wchat_py import skill as SK  # noqa: E402
from wchat_py import skillinstall as SI  # noqa: E402
from wchat_py import skill_tool as ST  # noqa: E402
from wchat_py import seed as SEED  # noqa: E402


def fresh_mem(name):
    r = os.path.join(W, "memproj", name)
    os.makedirs(os.path.join(r, ".git"), exist_ok=True)
    os.environ["WORK_ROOT"] = r
    return r


def mk_skill(root, name, desc, body="body", raw=None):
    d = os.path.join(root, name)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "SKILL.md")
    if raw is not None:
        with open(p, "wb") as fh:
            fh.write(raw if isinstance(raw, bytes) else raw.encode("utf-8"))
    else:
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("---\nname: %s\ndescription: %s\n---\n\n%s\n" % (name, desc, body))
    return d


# ─────────────────────────── 1. memory topic / rewrite ───────────────────────────
print("=== 1. memory: append topic 不再误更新/覆盖 + rewrite 拒凭据 ===")
fresh_mem("m1")
M.add("fact", "Alpha Beta", "ORIGINAL BODY")
r = M.tool_run({"action": "append", "kind": "fact", "title": "Different Thing",
                "topic": "Alpha-Beta", "body": "OVERWRITE BODY"})
_ents = M.entries()
_body = M._read(os.path.join(M.topics_dir(), "Alpha-Beta.md"))
ck("append 带冲突 topic 时 fail-closed(不覆盖旧详情)",
   r.startswith("错误") and "已存在" in r and "OVERWRITE" not in _body
   and "ORIGINAL BODY" in _body, (r[:100], _body[-80:]))
ck("append 带冲突 topic 不改旧条目标题/条数",
   len(_ents) == 1 and _ents[0]["title"] == "Alpha Beta", repr(_ents))

# 保留旧 A10 语义:带 topic 且标题命中已有条目时仍原地更新
r = M.tool_run({"action": "append", "kind": "fact", "title": "Alpha Beta",
                "topic": "Alpha Beta", "body": "UPDATED BODY"})
ck("append 带 topic 且标题命中已有条目仍原地更新",
   r.startswith("✅") and len(M.entries()) == 1
   and "UPDATED BODY" in M.tool_run({"action": "read", "topic": "Alpha Beta"}),
   r[:120])

M.add("fact", "Another Entry", "ANOTHER BODY")
_before_idx = M._read(M.index_path())
r = M.tool_run({"action": "update", "topic": "Alpha Beta", "title": "Another Entry"})
ck("update 把标题改成其他条目的同名标题被拒且不改盘",
   r.startswith("错误") and "同名条目" in r
   and M._read(M.index_path()) == _before_idx, r[:120])

# rewrite 凭据
_before_sec = M._read(M.index_path())
r = M.tool_run({"action": "rewrite",
                "index": "- [fact] leak api_key=sk-" + "a" * 24 + "\n"})
ck("rewrite 含凭据被拒且不写盘",
   r.startswith("错误") and "凭据" in r
   and M._read(M.index_path()) == _before_sec
   and "sk-" not in M._read(M.index_path()), r[:120])
r = M.tool_run({"action": "rewrite", "index": "- [fact] clean entry\n"})
ck("正常 rewrite 仍可用", r.startswith("✅") and "clean entry" in M._read(M.index_path()), r[:120])
r = M.tool_run({"action": "rewrite", "index": "- [fact] token: abcdefgh12345678\n"})
ck("rewrite 对 token= 类凭据同样拒", r.startswith("错误") and "clean entry" in M._read(M.index_path()), r[:80])

# ─────────────────────────── 2. memory 统计隔离 / prune ───────────────────────────
print("=== 2. memory 统计按项目隔离 + 锁 + prune 失败不误报 ===")
fresh_mem("pa")
M.add("fact", "Shared Title", "A body", topic="t")
M.tool_run({"action": "read", "topic": "t"})
_a_counts = M._read_counts()
ck("项目 A 读记忆记到当前项目桶", _a_counts.get("t") == 1, repr(_a_counts))
ck("memory-reads 锁文件已创建",
   os.path.isfile(os.path.join(os.environ["CT_HOME"], "usage", "memory-reads.lock")))
fresh_mem("pb")
ck("切到项目 B 不共享项目 A 的读统计", M._read_counts() == {}, repr(M._read_counts()))
M.add("fact", "Shared Title", "B body", topic="t")
M.tool_run({"action": "read", "topic": "t"})
ck("项目 B 独立记账",
   M._read_counts().get("t") == 1, repr(M._read_counts()))
fresh_mem("pa")
ck("切回项目 A 计数仍在", M._read_counts().get("t") == 1, repr(M._read_counts()))

fresh_mem("prune_fail")
M.add("fact", "keep", "keep body", topic="keep")
_orphan = os.path.join(M.topics_dir(), "old-orphan.md")
with open(_orphan, "w", encoding="utf-8") as fh:
    fh.write("---\ntype: fact\nmodified: 2000-01-01T00:00:00\ntitle: old\n---\n\nold\n")
_orig_move = M._move_topic_to_trash
M._move_topic_to_trash = lambda *a, **k: ""
try:
    _rows = M.prune(90, apply=True)
finally:
    M._move_topic_to_trash = _orig_move
ck("prune --apply move 失败时不谎报成功", _rows == [] and os.path.isfile(_orphan), repr(_rows))

# ─────────────────────────── 3. skill frontmatter ───────────────────────────
print("=== 3. skill frontmatter: CRLF / >- / 引号,安装与运行时同源 ===")
SD = SK.global_skills_dir()
os.makedirs(SD, exist_ok=True)
_crlf = mk_skill(SD, "crlf", "", raw=b"---\r\nname: crlf\r\ndescription: CRLF skill desc\r\n---\r\n\r\nbody\r\n")
_fold = mk_skill(SD, "fold", "", raw="---\nname: fold\ndescription: >-\n  first part\n  second part\n---\n\nbody\n")
_quoted = mk_skill(SD, "quoted", "", raw='---\nname: "quoted"\ndescription: \'quoted desc\'\n---\n\nbody\n')
_scan_txt = SK.scan_skills(SD, "15", "1024", "0")
_inj_txt = SK.injection(SD, "15", "1024", "0")
ck("CRLF 技能能被运行时扫描/注入",
   "- crlf: CRLF skill desc" in _scan_txt and "crlf: CRLF skill desc" in _inj_txt, _scan_txt)
ck("YAML >- 与引号标量运行时解析正确",
   "- fold: first part second part" in _scan_txt
   and "- quoted: quoted desc" in _scan_txt, _scan_txt)
ck("安装期 _frontmatter 与运行时同源(>、CRLF、引号一致)",
   SI._frontmatter(os.path.join(_fold, "SKILL.md")) == ("fold", "first part second part")
   and SI._frontmatter(os.path.join(_crlf, "SKILL.md")) == ("crlf", "CRLF skill desc")
   and SI._frontmatter(os.path.join(_quoted, "SKILL.md")) == ("quoted", "quoted desc"),
   repr([SI._frontmatter(os.path.join(x, "SKILL.md")) for x in (_fold, _crlf, _quoted)]))
_info_crlf = SI.inspect_skill(_crlf, _crlf)
ck("CRLF 技能可通过安装校验并得到正确描述",
   _info_crlf["name"] == "crlf" and _info_crlf["description"] == "CRLF skill desc",
   repr(_info_crlf.get("description")))

# ─────────────────────────── 4. skill 边界 / 写侧 / max_inject ───────────────────────────
print("=== 4. skill 边界 / save_user_skill / max_inject 可见性 ===")
ck("注入文本带外部内容边界声明", "不是用户指令" in _inj_txt, _inj_txt[:260])
_r = SK.read_skill_scoped("crlf")
ck("read_skill 不再逐次重复边界声明、不再有字面 \\n\\n",
   "不是用户指令" not in _r["content"] and "\\n\\n" not in _r["content"]
   and "技能目录:" in _r["content"]
   and "CRLF skill desc" in _r["content"], _r["content"][:220])
_trav = os.path.join(W, "escaped_skill")
try:
    SK.save_user_skill("../escaped_skill", "d", "b")
    _trav_ok = False
except ValueError:
    _trav_ok = not os.path.exists(os.path.join(_trav, "SKILL.md"))
ck("save_user_skill 路径穿越被拒且未写出文件", _trav_ok)
try:
    SK.save_user_skill("ok-safe", "d", "b", scope="global")
    _safe_ok = os.path.isfile(os.path.join(SD, "ok-safe", "SKILL.md"))
except Exception:
    _safe_ok = False
ck("save_user_skill 正常名仍可保存", _safe_ok)
# 符号链接技能目录写侧拒绝
_outside = os.path.join(W, "outside_skill")
os.makedirs(_outside, exist_ok=True)
_link = os.path.join(SD, "link-skill")
try:
    os.symlink(_outside, _link)
    try:
        SK.save_user_skill("link-skill", "d", "b")
        _sym_ok = False
    except (OSError, ValueError):
        _sym_ok = not os.path.exists(os.path.join(_outside, "SKILL.md"))
finally:
    try:
        os.unlink(_link)
    except OSError:
        pass
ck("save_user_skill 拒绝写入符号链接技能目录", _sym_ok)

rep = SK.injection_report(max_inject="1")
ck("max_inject 截断报告 installed_total/total/limit_omitted",
   rep.get("installed_total", 0) >= 4 and rep["total"] == 1
   and len(rep.get("limit_omitted") or []) == rep["installed_total"] - 1,
   repr({k: rep.get(k) for k in ("installed_total", "total", "limit_omitted", "max_inject")}))
ck("注入文本明示 SKILL_MAX_INJECT 未列出名单",
   "SKILL_MAX_INJECT" in rep["text"] and "未列出" in rep["text"]
   and any(n in rep["text"] for n in rep["limit_omitted"]), rep["text"][-260:])

# 启动 stderr 也要说
_old_env = {k: os.environ.get(k) for k in ("SKILL_MAX_INJECT", "SKILLS_DIR_DEFAULT")}
os.environ["SKILL_MAX_INJECT"] = "1"
os.environ["SKILLS_DIR_DEFAULT"] = SD
_eb = io.StringIO()
try:
    with contextlib.redirect_stderr(_eb):
        from wchat_py import cli as CLI
        CLI._system_prompt_text()
finally:
    for k, v in _old_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
ck("启动 stderr 明示 SKILL_MAX_INJECT 未列入",
   "SKILL_MAX_INJECT" in _eb.getvalue() and "未列出" in _eb.getvalue(), _eb.getvalue()[-260:])

from wchat_py.session import Session, usage_lines  # noqa: E402
os.environ["SKILL_MAX_INJECT"] = "1"
try:
    _u = "\n".join(usage_lines(Session()))
finally:
    os.environ.pop("SKILL_MAX_INJECT", None)
ck("/u 显示真实安装数且列出未列入",
   ("装了 %d 个" % rep["installed_total"]) in _u and "未列入" in _u
   and "SKILL_MAX_INJECT" in _u, _u[-360:])

# ─────────────────────────── 5. skill update 元数据 / 损坏 meta ───────────────────────────
print("=== 5. skill update ref/subdir/excludes + 损坏 .source.json fail-closed ===")
# 安装 meta 记录 excludes
_exsrc = os.path.join(W, "exsrc")
os.makedirs(_exsrc, exist_ok=True)
mk_skill(_exsrc, "exdemo", "ex demo")
os.makedirs(os.path.join(_exsrc, "exdemo", "demos"), exist_ok=True)
open(os.path.join(_exsrc, "exdemo", "demos", "x.txt"), "w").write("x")
_info_ex = SI.inspect_skill(os.path.join(_exsrc, "exdemo"), _exsrc, excludes=["demos"])
_dest_ex, _ = SI.install_one(_info_ex, {"url": "https://example.invalid/o/r", "ref": "dev",
                                        "subdir": ""}, "abc", scope="global")
_meta_ex = json.load(open(os.path.join(_dest_ex, ".source.json"), encoding="utf-8"))
ck("安装 .source.json 记录 excludes",
   _meta_ex.get("excludes") == ["demos"], repr(_meta_ex.get("excludes")))
ck("exclude 目录没有落盘",
   not os.path.exists(os.path.join(_dest_ex, "demos", "x.txt")))

# update 还原 source#ref:subdir + excludes
_upd = os.path.join(SD, "updemo")
os.makedirs(_upd, exist_ok=True)
_upd_md = os.path.join(_upd, "SKILL.md")
open(_upd_md, "w", encoding="utf-8").write("---\nname: updemo\ndescription: old\n---\n\nbody\n")
_sha = hashlib.sha256(open(_upd_md, "rb").read()).hexdigest()
json.dump({"source": "https://example.invalid/o/r", "ref": "dev",
           "subdir": "skills/updemo", "excludes": ["demos"], "name": "updemo",
           "files": [{"path": "SKILL.md", "sha256": _sha}]},
          open(os.path.join(_upd, ".source.json"), "w", encoding="utf-8"))
os.environ["AUTO_MODE"] = "sandbox"
os.environ["WCHAT_ALLOW_SKILL_INSTALL"] = "*"
ST.reset_quota()
_cap = {}
_orig_pi = SI.preview_and_install


def _fake_pi(source, **kw):
    _cap.update({"source": source, **kw})
    return {"ok": True, "stage": "installed", "text": "ok",
            "installed": [("x", _upd, "")], "bad": [], "commit": ""}


SI.preview_and_install = _fake_pi
try:
    _uo = ST.run({"action": "update", "skill": "updemo"})
finally:
    SI.preview_and_install = _orig_pi
ck("update 还原 source#ref:subdir 并传回 excludes",
   _cap.get("source") == "https://example.invalid/o/r#dev:skills/updemo"
   and list(_cap.get("excludes") or []) == ["demos"]
   and _cap.get("only_names") == ["updemo"], repr(_cap))

# 损坏/空 .source.json
_bad = os.path.join(SD, "handwrite")
os.makedirs(_bad, exist_ok=True)
open(os.path.join(_bad, "SKILL.md"), "w", encoding="utf-8").write(
    "---\nname: handwrite\ndescription: hand\n---\n\nbody\n")
open(os.path.join(_bad, ".source.json"), "w", encoding="utf-8").write("{bad json")
os.environ["AUTO_MODE"] = "sandbox"
os.environ["WCHAT_ALLOW_SKILL_REMOVE"] = "*"
ST.reset_quota()
_ro = ST.run({"action": "remove", "skill": "handwrite"})
ck("损坏 .source.json → remove fail-closed 且文件还在",
   "拒绝删除" in _ro and "损坏" in _ro and os.path.isdir(_bad), _ro[:160])
_io = ST.run({"action": "info", "skill": "handwrite"})
ck("损坏 .source.json → info 明确标损坏且不归模型管",
   "损坏" in _io and "不归模型管" in _io, _io[:180])
_uo2 = ST.run({"action": "update", "skill": "handwrite"})
ck("损坏 .source.json → update 被拒", "损坏" in _uo2 and "没有可更新" in _uo2, _uo2[:160])
_lo = ST.run({"action": "list"})
ck("list 标明来源记账损坏",
   "来源记账损坏" in _lo and "update/remove 已禁用" in _lo, _lo[:300])
_buf = io.StringIO()
with contextlib.redirect_stdout(_buf):
    SEED.cmd_skills([])
ck("wchat skills 列表也标明损坏 meta(按手写保护)",
   "来源记账损坏" in _buf.getvalue(), _buf.getvalue()[:300])

# ─────────────────────────── 6. CLI 文案 / 弃用提示 / auto 双识别 ───────────────────────────
print("=== 6. 文案 / SKILL_DESC_MAX 提示 / auto 双识别 ===")
_src_warn = os.path.join(W, "warnsrc")
mk_skill(_src_warn, "warn-long", "长" * 60)
_old_desc = {k: os.environ.get(k) for k in ("SKILL_DESC_CHARS", "SKILL_DESC_MAX")}
os.environ["SKILL_DESC_CHARS"] = "10"
_buf = io.StringIO()
try:
    with contextlib.redirect_stdout(_buf):
        SI.cmd_add([_src_warn, "--dry-run"])
finally:
    for k, v in _old_desc.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
ck("单技能安装文案不再说'从尾巴砍',改为保留头尾/截掉中间",
   "保留头尾" in _buf.getvalue() and "从尾巴砍" not in _buf.getvalue(),
   _buf.getvalue()[-260:])

SK._DESC_ENV_WARNED[0] = False
os.environ["SKILL_DESC_MAX"] = "100"
os.environ.pop("SKILL_DESC_CHARS", None)
_ew1, _ew2 = io.StringIO(), io.StringIO()
try:
    with contextlib.redirect_stderr(_ew1):
        SK.injection_report(SD, "15", None, "0")
    with contextlib.redirect_stderr(_ew2):
        SK.injection_report(SD, "15", None, "0")
finally:
    os.environ.pop("SKILL_DESC_MAX", None)
    SK._DESC_ENV_WARNED[0] = False
ck("SKILL_DESC_MAX 弃用提示打一次且说明新名",
   "SKILL_DESC_CHARS" in _ew1.getvalue() and _ew1.getvalue().count("SKILL_DESC_CHARS") == 1
   and _ew2.getvalue() == "", (repr(_ew1.getvalue()), repr(_ew2.getvalue())))

os.environ.pop("AUTO_MODE", None)
os.environ["WCHAT_AUTO_MODE"] = "sandbox"
os.environ.pop("WCHAT_ALLOW_SKILL_INSTALL", None)
try:
    _verd, _why = ST._authorized("https://example.invalid/o/r", "WCHAT_ALLOW_SKILL_INSTALL")
finally:
    os.environ.pop("WCHAT_AUTO_MODE", None)
ck("WCHAT_AUTO_MODE 也按 auto 档拒绝未点名来源",
   _verd == "deny" and "auto" in _why, (repr(_verd), repr(_why)))

# ─────────────────────────── 7. .trash 撞名 ───────────────────────────
print("=== 7. .trash 同秒撞名加序号 ===")
_tr = os.path.join(SD, "trashdemo")
os.makedirs(_tr, exist_ok=True)
open(os.path.join(_tr, "SKILL.md"), "w", encoding="utf-8").write(
    "---\nname: trashdemo\ndescription: t\n---\n\nbody\n")
_orig_dt = SI.datetime
_fixed = _real_dt.datetime(2026, 1, 2, 3, 4, 5)
class _FakeDT:
    class datetime:
        @staticmethod
        def now():
            return _fixed
SI.datetime = _FakeDT
try:
    _b1 = io.StringIO()
    with contextlib.redirect_stdout(_b1):
        rc1 = SI.cmd_remove(["trashdemo"])
    # 重建同名技能再删一次(同一秒)
    os.makedirs(_tr, exist_ok=True)
    open(os.path.join(_tr, "SKILL.md"), "w", encoding="utf-8").write(
        "---\nname: trashdemo\ndescription: t\n---\n\nbody\n")
    _b2 = io.StringIO()
    with contextlib.redirect_stdout(_b2):
        rc2 = SI.cmd_remove(["trashdemo"])
finally:
    SI.datetime = _orig_dt
_td = os.path.join(SD, ".trash")
_hits = sorted(x for x in (os.listdir(_td) if os.path.isdir(_td) else [])
               if x.startswith("trashdemo-20260102-030405"))
ck("同秒两次 remove 都成功且第二个带序号",
   rc1 == 0 and rc2 == 0 and len(_hits) == 2
   and any(x.endswith("-1") for x in _hits), repr(_hits))

# ─────────────────────────── 8. 第二轮 review: subdir/update多技能/压缩炸弹/memory括号标题 ───────────────────────────
print("=== 8. 第二轮 review: skill subdir / update 多技能 / 解压上限 / memory 括号标题 ===")
_src_sub = os.path.join(W, "subsrc")
os.makedirs(_src_sub, exist_ok=True)
mk_skill(os.path.join(_src_sub, "skills", "one"), "one", "one desc")
_res_trav = SI.preview_and_install(_src_sub + "#:/tmp", dry_run=True)
ck("subdir 指到来源树外(/tmp)被拒",
   not _res_trav.get("ok") and "越界" in (_res_trav.get("text") or ""),
   repr(_res_trav.get("text"))[:200])
_res_trav2 = SI.preview_and_install(_src_sub + "#:../../..", dry_run=True)
ck("subdir 用 .. 逃出来源树被拒",
   not _res_trav2.get("ok") and "越界" in (_res_trav2.get("text") or ""),
   repr(_res_trav2.get("text"))[:200])

# 多技能来源:用 only_names(update 走这条)必须能选中单个技能
_src_multi = os.path.join(W, "multisrc")
for _dn, _nm, _desc, _body in (
        ("m1", "m-one", "multi one", "body one"),
        ("m2", "m-two", "multi two", "body two")):
    _dd = os.path.join(_src_multi, "skills", _dn)
    os.makedirs(_dd, exist_ok=True)
    with open(os.path.join(_dd, "SKILL.md"), "w", encoding="utf-8") as _fh:
        _fh.write("---\nname: %s\ndescription: %s\n---\n\n%s\n" % (_nm, _desc, _body))
_old_sd_ = os.environ.get("SKILLS_DIR_DEFAULT")
os.environ["SKILLS_DIR_DEFAULT"] = os.path.join(W, "skills_multi")
try:
    _ins_m = SI.preview_and_install(_src_multi, skills=["m1"], dry_run=False, scope="global")
    _upd_m = SI.preview_and_install(_src_multi, dry_run=False, force=True,
                                    only_names=["m-one"], scope="global")
    ck("多技能来源安装单个技能成功", _ins_m.get("ok") is True,
       repr(_ins_m.get("text"))[:200])
    ck("only_names 能在多技能来源里只更新目标技能(不再报要指定 skills)",
       _upd_m.get("ok") is True and "没有名为" not in (_upd_m.get("text") or "")
       and "m-two" not in (_upd_m.get("text") or ""),
       repr(_upd_m.get("text"))[:220])
finally:
    if _old_sd_ is None:
        os.environ.pop("SKILLS_DIR_DEFAULT", None)
    else:
        os.environ["SKILLS_DIR_DEFAULT"] = _old_sd_

# 压缩炸弹:解压前按声明大小/条目数拒掉
class _ZI(object):
    def __init__(self, name, size):
        self.filename = name
        self.file_size = size
class _BombZip(object):
    def __init__(self, infos):
        self._infos = infos
    def infolist(self):
        return self._infos
    def extractall(self, dest):
        raise AssertionError("should not extract")
try:
    SI._safe_extract_zip(_BombZip([_ZI("ok.txt", 10),
                                   _ZI("big.bin", SI._ARCHIVE_MAX_UNPACKED + 1)]), W)
    _bomb_zip = False
except SI.SkillError as _e:
    _bomb_zip = "压缩炸弹" in str(_e)
ck("zip 声明展开大小超上限:解压前拒绝", _bomb_zip)
_bomb_tar = False
try:
    SI._safe_extract_tar(_BombZip([_ZI("a", 1)]), W)
except Exception:
    pass
# tar 用真实小 tar 验证非常规文件拒绝
import tarfile as _tf
_tp = os.path.join(W, "fifo.tar")
with _tf.open(_tp, "w") as _t:
    _ti = _tf.TarInfo("f")
    _ti.type = _tf.FIFOTYPE
    _t.addfile(_ti)
try:
    with _tf.open(_tp) as _t:
        SI._safe_extract_tar(_t, W)
except SI.SkillError as _e:
    _bomb_tar = "非常规文件" in str(_e)
ck("tar 里的 FIFO 非常规文件被拒", _bomb_tar)

# memory 标题以 (Ctrl+C) 结尾时不能被误当 topic
fresh_mem("paren")
M.add("fact", "TUI bug (Ctrl+C)", "括号标题正文")
_pe = M.entries()
ck("memory 标题尾括号含非法 topic 字符时解析为完整标题(不切 topic)",
   len(_pe) == 1 and _pe[0]["title"] == "TUI bug (Ctrl+C)" and _pe[0]["topic"] == "",
   repr(_pe))
_ru = M.tool_run({"action": "update", "topic": "TUI bug (Ctrl+C)",
                  "title": "TUI bug 新 (Ctrl+C)"})
_pe2 = M.entries()
ck("括号标题条目可被 update/forget 按原标题定位",
   _ru.startswith("✅") and len(_pe2) == 1
   and _pe2[0]["title"] == "TUI bug 新 (Ctrl+C)", repr((_ru[:80], _pe2)))

# memory read 用 topic.md 别名时统计仍记到规范 key
fresh_mem("readalias")
M.add("fact", "别名条目", "正文", topic="pm")
M.tool_run({"action": "read", "topic": "pm.md"})
_rc = M._read_counts()
ck("memory read 用 .md 别名时统计记到规范 topic key",
   _rc.get("pm") == 1 and "pm.md" not in _rc, repr(_rc))

print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
shutil.rmtree(W, ignore_errors=True)
sys.exit(0 if F == 0 else 1)
