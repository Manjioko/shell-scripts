#!/usr/bin/env python3
"""技能安装闸门:`wchat skills add/remove` 的六条铁律各一条断言。

**全离线**:所有"仓库"都是临时目录里现造的(`git init` + 提交),不联网、不装依赖。
只有这样才能进 `run_gates.sh` —— 一道需要网络的闸门等于一道随时会假红的闸门。

钉住的东西(每条都对应一个真实会踩的坑,见 `wchat_py/skillinstall.py` 文件头):
  1. 检出后**只装不跑**:装进来的 .py 里那句 `raise`/写文件绝不执行;
  2. 装之前必须能拿到"来源/文件数/依赖",`--dry-run` 不落盘;
  3. 已存在默认拒绝;`--force` 只改名备份,**旧内容一个字都不能少**;
  4. 软链一律**解引用成实体文件** —— 这条是变异目标:改回 `symlinks=True` 必须红;
  5. 指向仓库外的符号链接必须**在复制之前**被拒(否则 /etc/passwd 会被抄进技能目录);
  6. 落盘后 `.source.json` 有来源/commit/逐文件 sha256;`remove` 只移不删。

另钉三条"装完真能用":
  · 装完 `scan_skills(external=1)` 能看到它(软链仓库的经典故障:装上了但看不见);
  · `read_skill` 回给模型的正文里带**技能目录**(否则带脚本的技能必然跑不起来);
  · 依赖只打印、不安装。

用法:`python3 tests/skill_install_test.py`(可用 MODULE=… 指向变异体)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

MODULE = os.environ.get("MODULE") or "wchat_py.skillinstall"
import importlib  # noqa: E402
SI = importlib.import_module(MODULE)

P = F = 0


def ck(name, ok, detail=""):
    global P, F
    if ok:
        P += 1
        print("  ok   %s" % name)
    else:
        F += 1
        print("  FAIL %s%s" % (name, (": " + detail) if detail else ""))


W = tempfile.mkdtemp(prefix="skill_install_gate_")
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


def run(argv):
    """跑 CLI,返回 (rc, stdout+stderr)。"""
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = SI.main(list(argv))
    return rc, buf.getvalue()


print("=== 1. 发现:四种仓库形态都要认得 ===")
# 1a 根 SKILL.md(单技能仓库)
r_root = git_repo(mk_skill(os.path.join(W, "r_root"), "root-skill"))
cands = SI.discover(r_root)
ck("根 SKILL.md 被认出", [os.path.basename(c[0]) for c in cands] == ["r_root"], repr(cands))
# 1b skills/* 多技能
r_multi = os.path.join(W, "r_multi")
mk_skill(os.path.join(r_multi, "skills", "aa"), "aa")
mk_skill(os.path.join(r_multi, "skills", "bb"), "bb")
ck("skills/* 多技能都被认出", len(SI.discover(r_multi)) == 2, repr(SI.discover(r_multi)))
# 1c .claude-plugin/marketplace.json
r_plug = os.path.join(W, "r_plug")
mk_skill(os.path.join(r_plug, "skills", "cc"), "cc")
os.makedirs(os.path.join(r_plug, ".claude-plugin"), exist_ok=True)
with open(os.path.join(r_plug, ".claude-plugin", "marketplace.json"), "w") as fh:
    json.dump({"plugins": [{"name": "p", "source": "./"}]}, fh)
ck("marketplace.json 指向的目录被扫到", len(SI.discover(r_plug)) == 1, repr(SI.discover(r_plug)))
# 1d 软链样式(Auto-Redbook-Skills 那种):技能实体在链接目标那一层
r_link = os.path.join(W, "r_link")
mk_skill(r_link, "linked-skill")
os.makedirs(os.path.join(r_link, "skills", "linked-skill"), exist_ok=True)
os.symlink("../../SKILL.md", os.path.join(r_link, "skills", "linked-skill", "SKILL.md"))
os.makedirs(os.path.join(r_link, "scripts"), exist_ok=True)
open(os.path.join(r_link, "scripts", "run.py"), "w").write("print(1)\n")
cands = SI.discover(r_link)
ck("软链式技能被认出且只认一次(同一份 SKILL.md 不重复)",
   len(cands) == 1 and os.path.realpath(cands[0][0]) == os.path.realpath(r_link),
   repr(cands))
# 1e 分类分组布局:skills/<分类>/<技能>/SKILL.md(xiaohongshu-skills 那种)
r_cat = os.path.join(W, "r_cat")
mk_skill(os.path.join(r_cat, "skills", "01-内容创作", "aa"), "aa")
mk_skill(os.path.join(r_cat, "skills", "02-账号运营", "bb"), "bb")
cands = SI.discover(r_cat)
ck("skills/<分类>/<技能> 多一层分组也能发现",
   sorted(os.path.basename(c[0]) for c in cands) == ["aa", "bb"], repr(cands))
ck("--subdir 指到分类目录能发现其下技能",
   sorted(os.path.basename(c[0])
          for c in SI.discover(os.path.join(r_cat, "skills", "01-内容创作"))) == ["aa"])
# 1f marketplace.json 的 skills 显式数组(标准字段,旧代码只认 source 漏读它)
r_arr = os.path.join(W, "r_arr")
mk_skill(os.path.join(r_arr, "weird", "dd"), "dd")
mk_skill(os.path.join(r_arr, "weird", "ee"), "ee")
os.makedirs(os.path.join(r_arr, ".claude-plugin"), exist_ok=True)
with open(os.path.join(r_arr, ".claude-plugin", "marketplace.json"), "w") as fh:
    json.dump({"plugins": [{"name": "p", "source": "./",
                            "skills": ["./weird/dd", "./weird/ee"]}]}, fh)
cands = SI.discover(r_arr)
ck("marketplace.json 的 plugins[].skills 数组被解析(旧代码漏读 → 误报'没找到技能')",
   sorted(os.path.basename(c[0]) for c in cands) == ["dd", "ee"], repr(cands))

print("=== 2. 校验:不合格的必须在落盘前拒掉 ===")
bad = os.path.join(W, "bad_nodesc")
os.makedirs(bad, exist_ok=True)
open(os.path.join(bad, "SKILL.md"), "w").write("---\nname: nodesc\n---\n\nbody\n")
try:
    SI.inspect_skill(bad, bad)
    ck("缺 description → 拒", False, "没拒绝")
except SI.SkillError as e:
    ck("缺 description → 拒(它是唯一触发面,缺了等于没装)", "description" in str(e), str(e)[:80])

bad2 = os.path.join(W, "bad_name")
os.makedirs(bad2, exist_ok=True)
open(os.path.join(bad2, "SKILL.md"), "w").write(
    "---\nname: Bad Name Here\ndescription: d\n---\n\nb\n")
try:
    SI.inspect_skill(bad2, bad2)
    ck("非法名字 → 拒(不静默改名)", False, "没拒绝")
except SI.SkillError as e:
    ck("非法名字 → 拒(不静默改名)", "合法标识" in str(e), str(e)[:80])

big = os.path.join(W, "big")
mk_skill(big, "bigone")
open(os.path.join(big, "huge.bin"), "wb").write(b"x" * (64 * 1024))
try:
    SI.inspect_skill(big, big, max_bytes=1024)
    ck("超体积 → 拒", False, "没拒绝")
except SI.SkillError as e:
    ck("超体积 → 拒(否则 node_modules 会被搬进 ~/.ct/skills)", "上限" in str(e), str(e)[:80])

# `--name` 必须能救回不合法名字(报错文案就是这么建议的,不能建议了却做不到)
resc = os.path.join(W, "rescue")
os.makedirs(resc, exist_ok=True)
open(os.path.join(resc, "SKILL.md"), "w").write(
    "---\nname: Bad Name\ndescription: d\n---\n\nb\n")
_info = SI.inspect_skill(resc, resc, name_override="rescued-name")
ck("--name 能救回 frontmatter 里不合法的名字", _info["name"] == "rescued-name",
   repr(_info["name"]))

print("=== 3. 逃逸链接:复制之前就要拒(否则系统文件被抄进技能目录) ===")
esc = os.path.join(W, "esc")
mk_skill(esc, "escape")
open(os.path.join(W, "secret.txt"), "w").write("TOPSECRET\n")
os.symlink(os.path.join(W, "secret.txt"), os.path.join(esc, "leak.txt"))
try:
    SI.inspect_skill(esc, esc)
    ck("指向仓库外的符号链接 → 拒", False, "没拒绝")
except SI.SkillError as e:
    ck("指向仓库外的符号链接 → 拒", "符号链接" in str(e), str(e)[:100])
ck("被拒时目标目录没被创建", not os.path.exists(os.path.join(SKILLS, "escape")))

print("=== 4. 安装:解引用 / 记账 / 目录可见 ===")
src_link = os.path.join(W, "inst_link")
mk_skill(src_link, "installed-demo", "装机演示技能")
os.makedirs(os.path.join(src_link, "scripts"), exist_ok=True)
open(os.path.join(src_link, "scripts", "boom.py"), "w").write(
    "open(%r, 'w').write('EXECUTED')\nraise SystemExit('must not run')\n" % os.path.join(W, "ran.txt"))
open(os.path.join(src_link, "requirements.txt"), "w").write("playwright\n")
# 仓库里"资源文件用软链共享"很常见(真实例子:SKILL.md 本身、assets/themes/*.css)。
# 装进来必须是**实体副本**:保留链接的话,它在技能目录里指向一个不存在的相对路径,
# 表现为"技能装上了但样式/模板读不到"。
os.makedirs(os.path.join(src_link, "assets"), exist_ok=True)
os.makedirs(os.path.join(src_link, "shared"), exist_ok=True)
open(os.path.join(src_link, "shared", "theme.css"), "w").write("body{color:red}\n")
os.symlink("../shared/theme.css", os.path.join(src_link, "assets", "theme.css"))
git_repo(src_link)
rc, out = run(["add", src_link, "--yes"])
ck("安装成功 rc=0", rc == 0, out[-300:])
dest = os.path.join(SKILLS, "installed-demo")
ck("落在 <SKILLS>/<name>/SKILL.md", os.path.isfile(os.path.join(dest, "SKILL.md")))
ck("SKILL.md 是**实体文件**(不是软链:外置模式会跳过软链条目)", 
   not os.path.islink(os.path.join(dest, "SKILL.md")))
ck("**没有执行**仓库里的脚本(装 ≠ 跑)", not os.path.exists(os.path.join(W, "ran.txt")))
_theme = os.path.join(dest, "assets", "theme.css")
ck("仓库内的软链资源被**解引用成实体文件**(不是断链)",
   os.path.isfile(_theme) and not os.path.islink(_theme)
   and "color:red" in open(_theme, encoding="utf-8").read(),
   "isfile=%r islink=%r" % (os.path.isfile(_theme), os.path.islink(_theme)))
meta_p = os.path.join(dest, ".source.json")
ck(".source.json 存在", os.path.isfile(meta_p))
meta = json.load(open(meta_p, encoding="utf-8"))
ck(".source.json 有 source/installed_at/files",
   meta.get("source") and meta.get("installed_at") and meta.get("files"), repr(meta)[:160])
ck(".source.json 逐文件带 sha256",
   all(len(f.get("sha256", "")) == 64 for f in meta["files"]), repr(meta["files"][:1]))
ck("依赖文件被原样复制(说明只拷贝、没有解析安装)",
   os.path.isfile(os.path.join(dest, "requirements.txt")))
ck("装完没有多出 site-packages/node_modules(真的没装依赖)",
   not any(x in os.listdir(dest) for x in ("site-packages", "node_modules")))
ck("依赖清单出现在提示里", "requirements.txt" in out and "不会自动安装" in out, out[-260:])
# 装完必须能被注入侧看到
from wchat_py.skill import scan_skills, read_skill  # noqa: E402
_inject = scan_skills(SKILLS, "30", "200", "1")
ck("装完 scan_skills(external=1) 能看到它", "installed-demo" in _inject, _inject[:200])
_rd = read_skill("installed-demo", SKILLS, "30000", "1")
ck("read_skill 正文里带技能目录(否则带脚本的技能必然跑不起来)",
   os.path.join(SKILLS, "installed-demo") in _rd["content"], _rd["content"][:160])

print("=== 5. 已存在:默认拒;--force 只备份不删 ===")
rc, out = run(["add", src_link, "--yes"])
ck("重复安装被拒 rc≠0", rc != 0 and "已经存在" in out, out[-200:])
old = open(os.path.join(dest, "SKILL.md"), encoding="utf-8").read()
with open(os.path.join(dest, "LOCAL-EDIT.txt"), "w") as fh:
    fh.write("我自己加的\n")
rc, out = run(["add", src_link, "--yes", "--force"])
ck("--force 装成功", rc == 0, out[-200:])
baks = [d for d in os.listdir(SKILLS) if d.startswith(".bak-installed-demo-")]
ck("旧目录被改名备份(不是删除)", len(baks) == 1, repr(baks))
ck("备份名以 . 开头(否则 scan_skills 的 glob 会把它当成第二个同名技能)",
   all(b.startswith(".") for b in baks), repr(baks))
from wchat_py.skill import scan_skills as _scan  # noqa: E402
_now = _scan(SKILLS, "30", "200", "1")
ck("--force 之后注入列表里这个技能只出现一次(备份不混进来)",
   _now.count("installed-demo:") == 1, _now[:300])
ck("备份里保留了我改过的内容(一个字都没少)",
   os.path.isfile(os.path.join(SKILLS, baks[0], "LOCAL-EDIT.txt"))
   and open(os.path.join(SKILLS, baks[0], "SKILL.md"), encoding="utf-8").read() == old)

print("=== 6. --dry-run 不落盘;remove 只移不删 ===")
shutil.rmtree(os.path.join(SKILLS, "installed-demo"))
for d in baks:
    shutil.rmtree(os.path.join(SKILLS, d), ignore_errors=True)
src2 = os.path.join(W, "dry")
mk_skill(src2, "dry-run-demo")
rc, out = run(["add", src2, "--dry-run"])
ck("--dry-run 打印计划", rc == 0 and "dry-run" in out and "dry-run-demo" in out, out[-160:])
ck("--dry-run 真的没落盘", not os.path.exists(os.path.join(SKILLS, "dry-run-demo")))
run(["add", src2, "--yes"])
rc, out = run(["remove", "dry-run-demo"])
ck("remove rc=0", rc == 0, out[-160:])
ck("remove 之后技能目录里没有了", not os.path.exists(os.path.join(SKILLS, "dry-run-demo")))
trash = [d for d in os.listdir(os.path.join(SKILLS, ".trash")) if d.startswith("dry-run-demo-")]
ck("但内容在 .trash/ 里(不删除,可恢复)", len(trash) == 1
   and os.path.isfile(os.path.join(SKILLS, ".trash", trash[0], "SKILL.md")))

print("=== 7. 不支持来源/多技能仓库:说清怎么办,不猜 ===")
try:
    SI.parse_source("/nonexistent/xyz")
    ck("不存在的本地路径 → 拒", False, "没拒绝")
except SI.SkillError as e:
    ck("不存在的本地路径 → 拒", "看不懂" in str(e) or "不是目录" in str(e), str(e)[:80])
rc, out = run(["add", r_multi, "--yes"])
ck("多技能仓库不给 --subdir 时报错并列出候选", rc != 0 and "aa" in out and "--subdir" in out,
   out[-300:])
# 分类分组布局:--subdir 指到分类目录(其下只有一个技能)应能装上
r_catone = os.path.join(W, "r_catone")
mk_skill(os.path.join(r_catone, "skills", "01-内容创作", "solo"), "solo")
rc, out = run(["add", r_catone, "--subdir", os.path.join("skills", "01-内容创作"), "--yes"])
ck("--subdir 指到分类目录可装上其唯一技能(嵌套布局不再'没找到技能')",
   rc == 0 and os.path.isfile(os.path.join(SKILLS, "solo", "SKILL.md")), out[-240:])

print("=== 8. 多技能选择:--skill / --all / 重名歧义 / 上下文预算 ===")
# --skill 精确选一个(其余不装)
r_sel = os.path.join(W, "r_sel")
mk_skill(os.path.join(r_sel, "skills", "c1", "alpha"), "alpha")
mk_skill(os.path.join(r_sel, "skills", "c1", "beta"), "beta")
rc, out = run(["add", r_sel, "--skill", "alpha", "--yes"])
ck("--skill 精确选一个安装(其余不装)",
   rc == 0 and os.path.isfile(os.path.join(SKILLS, "alpha", "SKILL.md"))
   and not os.path.exists(os.path.join(SKILLS, "beta")), out[-240:])
# --all 一次装全部
r_all = os.path.join(W, "r_all")
mk_skill(os.path.join(r_all, "skills", "c2", "gamma"), "gamma")
mk_skill(os.path.join(r_all, "skills", "c2", "delta"), "delta")
rc, out = run(["add", r_all, "--all", "--yes"])
ck("--all 一次装全部",
   rc == 0 and os.path.isfile(os.path.join(SKILLS, "gamma", "SKILL.md"))
   and os.path.isfile(os.path.join(SKILLS, "delta", "SKILL.md")), out[-240:])
# --all 超过 SKILL_MAX_INJECT 要明说"装进去≠生效"
os.environ["SKILL_MAX_INJECT"] = "1"
r_budget = os.path.join(W, "r_budget")
mk_skill(os.path.join(r_budget, "skills", "c2", "e1"), "e1")
mk_skill(os.path.join(r_budget, "skills", "c2", "e2"), "e2")
rc, out = run(["add", r_budget, "--all", "--yes"])
ck("超过 SKILL_MAX_INJECT 时提示'只注入最新 N 个'(装≠生效)",
   rc == 0 and "SKILL_MAX_INJECT" in out and "只注入" in out, out[-260:])
del os.environ["SKILL_MAX_INJECT"]
# 重名 basename:必须报歧义,不能静默选错
r_amb = os.path.join(W, "r_amb")
mk_skill(os.path.join(r_amb, "skills", "c3", "dup"), "dup3")
mk_skill(os.path.join(r_amb, "skills", "c4", "dup"), "dup4")
rc, out = run(["add", r_amb, "--skill", "dup", "--yes"])
ck("--skill 遇重名 basename 报歧义(不静默选错)", rc != 0 and "多个" in out, out[-200:])
# --skill 找不到要报错
rc, out = run(["add", r_sel, "--skill", "nosuch", "--yes"])
ck("--skill 找不到时明确报错", rc != 0 and "找不到" in out, out[-200:])
# --all 与 --skill 互斥
rc, out = run(["add", r_sel, "--all", "--skill", "alpha", "--yes"])
ck("--all 与 --skill 互斥报错", rc != 0 and "二选一" in out, out[-200:])
# 选中的全部不合格(缺 description)→ 失败码,不能假装成功
r_badsel = os.path.join(W, "r_badsel")
for nm in ("x1", "x2"):
    os.makedirs(os.path.join(r_badsel, "skills", nm), exist_ok=True)
    open(os.path.join(r_badsel, "skills", nm, "SKILL.md"), "w").write(
        "---\nname: %s\n---\n\nbody\n" % nm)  # 无 description
rc, out = run(["add", r_badsel, "--all", "--yes"])
ck("选中的全部不合格 → rc≠0 且指出原因", rc != 0 and "未通过校验" in out, out[-200:])

# ---- 压缩包来源(.zip / .tar.gz) --------------------------------------------
# 这组是补的真回归:archive 分支此前**一条测试都没有**,于是两个 bug 一直潜伏
# (2026-12 装官方 wechatide-skill 的 zip 时炸出来):
#   · `dest` 没 realpath,而落点做了 realpath —— macOS 上 /var→/private/var,
#     前缀恒不匹配 ⇒ **任何**压缩包都被判"越界";
#   · `import tarfile` 写在 else 分支,except 求值时未定义 ⇒ 真实错误被
#     UnboundLocalError 掩盖,用户看到的是看不懂的崩溃。
import zipfile as _zf
import tarfile as _tf

def _mk_zip(path, entries):
    """entries = [(arcname, bytes)];以 `/` 结尾的当作目录条目。"""
    with _zf.ZipFile(path, "w") as z:
        for name, data in entries:
            z.writestr(name, data)

_z = os.path.join(W, "src.zip")
_mk_zip(_z, [
    ("pkg/", b""),                                    # ← 目录条目(曾经必被判越界)
    ("pkg/skills/", b""),
    ("pkg/skills/zipped/", b""),
    ("pkg/skills/zipped/SKILL.md",
     b"---\nname: zipped\ndescription: from a zip\n---\n\nbody\n"),
])
rc, out = run(["add", _z, "--all", "--yes"])
ck("zip 来源能装(目录条目不再被误判越界)", rc == 0 and "zipped" in out, out[-300:])
ck("zip 装进来的正文可读",
   os.path.isfile(os.path.join(SKILLS, "zipped", "SKILL.md")), "missing")

# tar.gz 同一条路(且验证 tarfile 已在模块级 import,不再 UnboundLocalError)
_tg = os.path.join(W, "src.tar.gz")
_src = os.path.join(W, "tarsrc")
os.makedirs(os.path.join(_src, "pkg", "skills", "tarred"), exist_ok=True)
open(os.path.join(_src, "pkg", "skills", "tarred", "SKILL.md"), "w").write(
    "---\nname: tarred\ndescription: from a tarball\n---\n\nbody\n")
with _tf.open(_tg, "w:gz") as t:
    t.add(_src, arcname=".")
rc, out = run(["add", _tg, "--all", "--yes"])
ck("tar.gz 来源能装", rc == 0 and "tarred" in out, out[-300:])

# 安全语义不能被这次修复削弱:`../../` 逃逸条目仍必须拒
_bad = os.path.join(W, "evil.zip")
_mk_zip(_bad, [("../escape/SKILL.md",
                b"---\nname: evil\ndescription: should be rejected\n---\n")])
rc, out = run(["add", _bad, "--all", "--yes"])
ck("zip 里的 ../ 逃逸条目仍被拒", rc != 0 and ("越界" in out or "逃逸" in out), out[-300:])
ck("被拒的逃逸技能没有落盘",
   not os.path.isdir(os.path.join(SKILLS, "evil")), "evil exists!")

# 压缩包**直链**:官方技能就是 https://…/xxx.zip 这么发的。
# 只测分类,不联网(离线闸门):确认 URL 被认成 archive 而不是"看不懂的仓库地址"。
from wchat_py.skillinstall import parse_source
ck("http 的 .zip 直链认成 archive(不是 git)",
   parse_source("https://h.example.com/a/b/c/skill-1.0.zip")["kind"] == "archive", "wrong kind")
ck("带查询串的 .zip 也认",
   parse_source("https://h.example.com/x.zip?token=abc")["kind"] == "archive", "wrong kind")
ck("http 的 .tar.gz 直链认",
   parse_source("https://h.example.com/x.tar.gz")["kind"] == "archive", "wrong kind")
# 不能因此把普通 git 仓库误判成压缩包
ck("普通 https git 仓库仍是 git",
   parse_source("https://github.com/octo/repo")["kind"] == "git", "wrong kind")
ck("带 tree 子目录仍解析出 subdir",
   parse_source("https://github.com/octo/repo/tree/main/sub")["subdir"] == "sub", "wrong subdir")

print("=== 9. 名字三方一致:frontmatter / 目录名 / read_skill ===")
# 真实故障(2026-12,装 https://github.com/pacb9148/uiux-promax-skill):7 个技能里
# 6 个的 frontmatter 写成 `name: ckm:design` —— `ckm:` 是 **Claude Code 插件的命名空间**
# (该仓库 `.claude-plugin/marketplace.json` + `metadata.author: claudekit`),前缀是插件
# 身份,不是技能身份,真名就是冒号后面那段(与目录名一致)。旧代码拿带前缀的名字去卡
# `[a-z0-9-]`,于是 7 个只装上 1 个,其余全被判"不是合法标识"。
# 更贵的一半是:报错建议的 `--name` 只改目录名,`SKILL.md` 里的 name 原样保留,而
# 注入侧按 frontmatter 列名字、读取侧按目录名找文件 ⇒ 装完列着一个 `read_skill`
# 永远读不到的名字,且没有任何报错。
from wchat_py.skill import read_skill as _read_skill  # noqa: E402

r_ns = os.path.join(W, "r_ns")
mk_skill(os.path.join(r_ns, "skills", "nsone"), "ckm:ns-one")
mk_skill(os.path.join(r_ns, "skills", "nstwo"), "ckm:nstwo")
rc, out = run(["add", r_ns, "--all", "--yes"])
_ns_md = os.path.join(SKILLS, "ns-one", "SKILL.md")
ck("frontmatter 的 `ckm:` 命名空间前缀能装(不再被判非法)",
   rc == 0 and os.path.isfile(_ns_md), out[-300:])
_md = open(_ns_md, encoding="utf-8").read() if os.path.isfile(_ns_md) else ""
ck("装进来的 SKILL.md 的 name 被改成安装名(注入名与目录名必须同源)",
   "name: ns-one" in _md and "ckm:" not in _md.split("---")[1], _md[:140])
_line = _scan(SKILLS, "30", "200", "1")
ck("注入列表里的名字 == 目录名(不列一个读不到的名字)",
   "- ns-one:" in _line, _line[:400])
_rd = _read_skill("ns-one", SKILLS, "30000", "1")
ck("read_skill 用列表里的名字能读到(三方一致)",
   _rd["status"].startswith(" 已读取技能"), _rd["content"][:80])
# `--name` 覆盖同样要落进 SKILL.md,否则"救回来"的名字照样读不到
r_nm = os.path.join(W, "r_nm")
mk_skill(os.path.join(r_nm, "skills", "rename-me"), "ckm:orig-name")
rc, out = run(["add", r_nm, "--skill", "rename-me", "--name", "renamed-x", "--yes"])
_nm_md = os.path.join(SKILLS, "renamed-x", "SKILL.md")
ck("--name 覆盖后 SKILL.md 里的 name 同步改掉",
   rc == 0 and os.path.isfile(_nm_md) and "name: renamed-x" in
   open(_nm_md, encoding="utf-8").read(), out[-300:])
ck("--name 之后注入名也是新名且 read_skill 能读",
   "- renamed-x:" in _scan(SKILLS, "30", "200", "1")
   and _read_skill("renamed-x", SKILLS, "30000", "1")["status"].startswith(" 已读取技能"))
# 归一不能变成"什么都洗":没有命名空间前缀的脏名字仍然必须拒(否则目录名/列表名/正文名三方不一致)
r_dirty = os.path.join(W, "r_dirty")
mk_skill(os.path.join(r_dirty, "skills", "dirtyone"), "Bad Name Here")
rc, out = run(["add", r_dirty, "--all", "--yes"])
ck("没有命名空间前缀的非法名仍然拒(不做无依据的清洗)",
   rc != 0 and "合法标识" in out, out[-220:])

print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
shutil.rmtree(W, ignore_errors=True)
sys.exit(0 if F == 0 else 1)