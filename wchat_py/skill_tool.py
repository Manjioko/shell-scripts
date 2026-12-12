#!/usr/bin/env python3
"""skill_tool —— 把技能管理下放给模型(工具名 `skill`,一个工具 + action 枚举)。

## 为什么要有它

模型原来只能走 `run_shell_command` 跑 `wchat skills add <来源> --all --yes`:
人只被问一句"是否执行这条命令",看不到来源 / commit / 文件数 / 体积 / 依赖 / 描述预算,
也没有专用审计。实测该命令**不撞任何硬墙**(H14 只认包管理器动词) —— 这条野路一直是敞开的。
这里把它收进正规入口,与 `mcp_admin` 收编"模型自己跑 npx mcporter"同一个动机。

## 为什么是"一个工具 + action"而不是三个工具

工具定义在请求体**最前面**,多一个工具就多一份**每次请求**的常驻 token;更糟的是
定义一变就废掉整段前缀缓存(`mcp_bridge` 记过 314 万全价 token 的教训)。
形状借自 `mcp_admin`:只读优先、写操作带门、**描述静态**(状态走返回值)。

| action | 做什么 | 授权 |
|---|---|---|
| `list`  | 列已装技能:名字 / 来源 / commit / 有无本地改动 | 不需要(只读) |
| `info`  | 单个技能详情 + 逐文件比对本地改动 | 不需要(只读) |
| `install` | 装(默认**只预览**) | `--allow-skill-install` |
| `update`  | 按 `.source.json` 记的来源重拉;本地有改动**先问人** | `--allow-skill-install` |
| `remove`  | 移进 `.trash`(可恢复) | `--allow-skill-remove`(**单独授权,默认关**) |

## 护栏必须在**本模块内**,不能指望硬墙

`hardwall` / `_path_guard` 只在 `run_shell_command` 与文件工具里跑;工具路线**绕过**它们。

1. **授权是启动时一次批好**,模型不能在会话里自己加(与 `--allow-write` 同一条纪律)。
2. **只动"第三方装的"**:必须有 `.source.json`。随包技能(`ct-home-layout` 等)与
   人手写的技能一律拒 —— 那是本项目丢过 5 个文件的那类资产。
3. **`remove` 不真删**:移进 `.trash/<名字>-<时间戳>/`,返回里给恢复办法。
4. **`update` 遇到本地改动不静默覆盖**:逐文件 sha256 比 `.source.json` 的记账,
   有改动就**先问人**(口子留给人选),旧目录另外改名 `.bak-*` 备份。
5. **每次放行/拒绝都写审计**(`kind=skill`,含 action 与 verdict)。

## 明确不做的事

· **不执行仓库里的任何代码、不装依赖** —— 沿用 `skillinstall` 的"只 clone / 只 copytree"。
· **装完不重建 system** —— 技能列表下次会话生效;`install`/`update` 后本会话靠
  `read_skill`(按目录名找文件)立即可读,返回文案如实说明。
· **不让模型自己改写 SKILL.md 正文** —— 技能是常驻上下文、模型会照着执行的指令,
  能自己写就等于自我提权闭环。要沉淀经验走 `-skill`(模型出草稿、人确认落盘)。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys

# 本会话已落盘的次数(配额)。进程内计数:与 bash 的 AUTO_MAX_INSTALLS 同语义
# (它是 shell 变量,重开会话清零)。
_QUOTA_USED = [0]

# `_confirm_*` 把"为什么没批"带回来给 run() 写审计。
# 用一个单元素 list 传值,是因为确认回调的签名被固定成 `confirm(text) -> bool`,
# 不能返回别的东西。
_REASON = [""]

ACTIONS = ("install", "update", "remove", "list", "info")


def reset_quota():
    """清空本会话配额计数(测试与"换会话"复用同一进程时用)。"""
    _QUOTA_USED[0] = 0


def _quota():
    try:
        return int(os.environ.get("AUTO_MAX_INSTALLS", "5"))
    except (TypeError, ValueError):
        return 5


def _audit(verdict, action="", **fields):
    """落一条审计。失败不抛(审计不该把功能打死),但调用点一个不少。"""
    try:
        from wchat_py import audit as _au
        _au.record(os.environ.get("AUTO_AUDIT_LOG", ""), "skill",
                   rule="SKILL", action=action, verdict=verdict, **fields)
    except Exception:
        pass


# ─────────────────────────────────────────────────── 已装技能的元信息
def _home():
    from wchat_py.skillinstall import skills_home
    return skills_home()


def _meta(dest):
    """读 `.source.json`。返回 dict 或 None(= 随包/手写,**不归模型管**)。"""
    p = os.path.join(dest, ".source.json")
    if not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            m = json.load(f) or {}
        return m if isinstance(m, dict) else None
    except (OSError, ValueError):
        return {}


def _sha256(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def _local_changes(dest):
    """按 `.source.json` 的逐文件 sha256 找出**本地改过**的文件。返回 (改过, 新增, 缺失)。

    为什么不能复用 `seed.skills_status()`:那个函数是拿"包里的同名技能"比内容的,
    第三方技能在包里没有同名 ⇒ 它永远返回 False(实测)。技能这块必须自己比记账。
    """
    m = _meta(dest) or {}
    files = m.get("files") or []
    changed, missing = [], []
    seen = set()
    for f in files:
        if not isinstance(f, dict):
            continue
        rel = f.get("path") or ""
        if not rel:
            continue
        seen.add(rel)
        p = os.path.join(dest, rel)
        if not os.path.isfile(p):
            missing.append(rel)
        elif f.get("sha256") and _sha256(p) != f["sha256"]:
            changed.append(rel)
    added = []
    for dirpath, dirnames, filenames in os.walk(dest):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for n in filenames:
            rel = os.path.relpath(os.path.join(dirpath, n), dest)
            if rel.startswith(".") or rel == ".source.json":
                continue
            if rel not in seen:
                added.append(rel)
    return changed, added, missing


def _skill_dest(name):
    """校验名字并返回目标目录。**名字必须已存在于技能目录**,否则 None。"""
    if not name or "/" in name or "\\" in name or name.startswith(".") or ".." in name:
        return None
    from wchat_py.skillinstall import norm_name
    try:
        n = norm_name(name)
    except Exception:
        return None
    d = os.path.join(_home(), n)
    return d if os.path.isdir(d) else None


# ─────────────────────────────────────────────────── 来源归一与授权匹配
def _norm_source(s):
    """归一化来源,用于**点名匹配**(不是用于 fetch —— fetch 仍走 parse_source)。

    · URL:去查询串/锚点、去尾斜杠、去 `.git`、整体 lower;
    · `owner/repo` 短名:按 parse_source 的同一规则补成 GitHub URL;
    · 本地路径:realpath(符号链接/相对路径都归一)。

    ⚠ URL 那个 `.lower()` 会把 `#ref` 的分支名也小写 —— 授权匹配可以接受
    (它只回答"用户点过这个来源吗"),但**不能**拿归一串去做 fetch。
    """
    s = str(s or "").strip()
    if not s:
        return ""
    if s.lower().startswith(("http://", "https://")):
        s = s.split("?")[0].split("#")[0].rstrip("/")
        if s.lower().endswith(".git"):
            s = s[:-4]
        return s.lower()
    p = os.path.expanduser(s)
    if os.path.exists(p):
        return os.path.realpath(p)
    if re.match(r"^[\w.-]+/[\w.-]+$", s):
        return ("https://github.com/" + s).lower()
    return s.rstrip("/").lower()


def _source_matches(src, toks):
    """来源是否在人点名的名单里。**严格相等**(归一后),不做前缀/包含匹配 ——
    `github.com/foo` 不该顺带放行 `github.com/foo-evil`。"""
    n = _norm_source(src)
    if not n:
        return False
    for t in toks:
        t = (t or "").strip()
        if t == "*":
            return True
        if _norm_source(t) == n:
            return True
    return False


def _tokens(env_name):
    raw = os.environ.get(env_name) or ""
    return [x for x in raw.replace(",", " ").split() if x]


def _authorized(src, env_name):
    """返回 (verdict, reason)。verdict ∈ `allow` / `deny` / `ask`。

    `ask` = 非 auto 档且未点名:交给人逐字确认(不直接拒,但也不自动放行)。
    """
    if _source_matches(src, _tokens(env_name)):
        return "allow", "已授权来源"
    if os.environ.get("AUTO_MODE") in ("full", "sandbox", "read"):
        return "deny", "auto 档未点名该来源"
    return "ask", ""


# ─────────────────────────────────────────────────── 文案
def _deny_text(action, reason):
    """拒绝文案。**必须堵住绕路** —— 否则模型会转头去 shell 白烧两轮。

    还要**说准原因**:把"没人能确认"写成"未授权"会让人去加授权参数,
    加了也没用 —— 这是项目里反复出现的"文案与真实原因不符"。
    """
    _no_tty = "非交互" in (reason or "")
    if action == "remove":
        if _no_tty:
            return ("[SKILL] 没能删除技能:当前是**非交互环境**,没有人能确认删除。\n"
                    "删除是破坏性动作,必须有明确的人为确认(或启动时 "
                    "--allow-skill-remove 点名授权)。\n"
                    "替代:请用户自己执行 wchat skills remove <名字>;"
                    "不要改用 run_shell_command 跑 rm -rf ~/.ct/skills。")
        return ("[SKILL] 未授权删除技能(%s)。\n"
                "删除是破坏性动作,**默认关闭**,要单独授权:\n"
                "  · 请用户自己执行: wchat skills remove <名字>\n"
                "  · 或重启 wchat 时加 --allow-skill-remove <名字|*>\n"
                "注意:`--allow-skill-install` **不会**顺带放行删除 —— 两个面是分开的。\n"
                "不要改用 run_shell_command 跑 wchat skills remove / rm -rf ~/.ct/skills。"
                % (reason or "未授权"))
    _what = "更新" if action == "update" else "安装"
    if _no_tty:
        return ("[SKILL] 没能%s技能:当前是**非交互环境**,没有人能确认。\n"
                "%s要人明确同意;无人值守时请在启动参数里点名授权,"
                "或让用户自己跑 wchat skills add。\n"
                "不要改用 run_shell_command 跑 wchat skills add —— 那条路没有预览、"
                "也没有专用审计。" % (_what, _what))
    return ("[SKILL] 未授权%s技能(%s)。\n"
            "替代:\n"
            "  · 请用户自己执行: wchat skills add <来源> --all --yes\n"
            "  · 或重启 wchat 时加 --allow-skill-install <来源>(点过名才免逐字确认)\n"
            "不要改用 run_shell_command 跑 wchat skills add —— 那条路没有预览、"
            "没有专用审计,而且会再弹一次确认。" % (_what, reason or "未授权"))


def _preview_hint(text):
    """预览尾巴:告诉模型下一步该做什么(它是"想做事"的时候才读工具结果)。"""
    return (text.rstrip("\n") + "\n"
            "▶ 以上为预览,**未落盘**。请把这段原样转述给用户并请他确认;"
            "得到明确同意后再用同一个 source 传 dry_run=false 安装。")


def _installed_tail(res, action="install"):
    """落盘后的补充说明:生效时机 / 撤销 / 注入预算。"""
    names = [os.path.basename(d.rstrip("/")) for _l, d, _b in (res.get("installed") or [])]
    out = []
    if names:
        if action == "update":
            out.append("本会话 read_skill(%s) 就能读到新内容(路径没变);"
                       "可用技能列表里的**描述**若要更新需下次会话。"
                       % "、".join('"%s"' % n for n in names))
        else:
            out.append("本会话可直接 read_skill(%s) 读全文(按目录名找文件);"
                       "可用技能列表**下次会话**生效。"
                       % "、".join('"%s"' % n for n in names))
        out.append("撤销: 用 action=remove(skill 名) 或让用户跑 wchat skills remove")
    try:
        mi = int(os.environ.get("SKILL_MAX_INJECT", "15"))
    except (TypeError, ValueError):
        mi = 15
    try:
        from wchat_py import skill as _sk
        cur = _sk.scan_skills(_home(), str(mi), os.environ.get("SKILL_DESC_MAX", "200"),
                              os.environ.get("SKILLS_DIR_EXTERNAL", "0"))
        n = sum(1 for ln in cur.split("\n") if ln.startswith("- "))
        if n >= mi:
            out.append("⚠ 已装技能数已达注入上限 %d,更早装的技能可能不再出现在可用技能列表。"
                       % mi)
    except Exception:
        pass
    return "\n".join(out)


# ─────────────────────────────────────────────────── 确认
def _confirm_available():
    """有没有人能回答确认:要么 TUI 的弹窗钩子在,要么 stdin 是真终端。

    只看 `isatty` 不够 —— **管道喂 yes** 会让 readline 读到 "yes" 从而"批准",
    那是把无人值守当成有人签字。所以这一层先挡,`_confirm_*` 里再兜一次。
    """
    try:
        from wchat_py import render as _r
        if _r._CONFIRM_HOOK[0] is not None:
            return True
    except Exception:
        pass
    return sys.stdin.isatty()


def _ask_human(title, text, ask, strict=True):
    """把 `text` 摊给人看,再问一句。返回是否批准;原因写进 `_REASON`。"""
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
    ok = confirm_block(title, strict=strict, ask=ask)
    _REASON[0] = "human_yes" if ok else "human_no"
    return ok


def _confirm_and_record(text):
    """install/update 的确认回调。strict:装进来的是一段常驻上下文、模型**可能照着执行**的第三方文本。"""
    return _ask_human("安装第三方技能(来源见上)", text, ask="是否安装")


def _as_bool(v, default=True):
    """`dry_run` 宽容解析:模型偶尔会传字符串 "false"。"""
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() not in ("false", "0", "no", "off", "")


# ─────────────────────────────────────────────────── 只读动作
def _do_list():
    """列出已装技能。**不需要授权**:只读本地文件,不联网。"""
    home = _home()
    try:
        names = sorted(d for d in os.listdir(home)
                       if not d.startswith(".") and os.path.isdir(os.path.join(home, d)))
    except OSError as e:
        if not os.path.isdir(home):
            # 全新机器还没装过任何技能 —— 这不是错误,别用"错误:"吓人。
            return ("技能目录还不存在(%s):**还没装过任何技能**。\n"
                    "要装:用 action=install,source 填 owner/repo 或 https URL(默认只预览)。"
                    % home)
        return "错误:读不了技能目录 %s: %s" % (home, e)
    if not names:
        return "技能目录里还没有技能(目录: %s)。" % home
    third, packed = [], []
    for n in names:
        d = os.path.join(home, n)
        m = _meta(d)
        if m is None:
            packed.append(n)
            continue
        ch, ad, ms = _local_changes(d)
        third.append((n, m.get("source") or "?", m.get("commit") or "",
                      len(ch) + len(ad) + len(ms)))
    out = ["**已装技能**: %d 个(目录: %s)" % (len(names), home)]
    if third:
        out.append("\n第三方装的(可 install/update/remove):")
        for n, src, commit, dirty in third:
            tag = ("  ⚠ 本地改过 %d 个文件,update 会先问" % dirty) if dirty else ""
            out.append("  · %-28s %s%s%s"
                       % (n, src, (" @ " + commit) if commit else "", tag))
    if packed:
        out.append("\n随包 / 手写的(**不归模型管**,只能由用户手动处理):")
        for n in packed:
            out.append("  · %s" % n)
    out.append("\n提示:update/remove 只对上面「第三方装的」有效。"
               "detail 用 action=info 看单个技能。")
    return "\n".join(out)


def _do_info(name):
    d = _skill_dest(name)
    if not d:
        return "错误:技能 %r 不存在(或名字不合法)。先用 action=list 看有哪些。" % name
    m = _meta(d)
    if m is None:
        return ("技能 %s 是**随包 / 手写的**(没有 .source.json),不归模型管:\n"
                "  来源不可知、也没法判断有没有被本地改过。\n"
                "  要删/改请让用户自己执行 wchat skills remove %s,"
                "或用文件工具在工作目录里改。" % (name, name))
    ch, ad, ms = _local_changes(d)
    files = m.get("files") or []
    out = ["技能 %s" % name,
           "  来源: %s" % (m.get("source") or "?"),
           "  ref:  %s" % (m.get("ref") or "-"),
           "  commit: %s" % (m.get("commit") or "-"),
           "  安装时间: %s" % (m.get("installed_at") or "-"),
           "  目录: %s" % d,
           "  记账: %d 个文件(逐文件 sha256)" % len(files),
           "  本地改动: %s" % ("无" if not (ch or ad or ms) else
                            "改过 %d / 新增 %d / 缺失 %d" % (len(ch), len(ad), len(ms)))]
    for label, items in (("改过", ch), ("新增", ad), ("缺失", ms)):
        for x in items[:8]:
            out.append("    %s: %s" % (label, x))
        if len(items) > 8:
            out.append("    %s: …(共 %d 个)" % (label, len(items)))
    out.append("\n可做: action=update 更新(有本地改动会先问)/ action=remove 移进 .trash")
    return "\n".join(out)


# ─────────────────────────────────────────────────── 写动作:install
def _do_install(a):
    from wchat_py import skillinstall as SI

    source = str(a.get("source") or "").strip()
    if not source:
        return ("错误:install 需要 source。填 owner/repo、https URL、本地目录或 "
                ".zip/.tar.gz 路径;多技能来源再用 skills 指定装哪些。")
    skills = a.get("skills") or []
    if isinstance(skills, str):
        skills = [x for x in re.split(r"[\s,]+", skills) if x]
    elif not isinstance(skills, list):
        skills = []
    name = str(a.get("name") or "").strip()
    dry = _as_bool(a.get("dry_run"), True)

    # ── 预览:永远允许(先看清楚装什么,本身是安全的)──
    if dry:
        res = SI.preview_and_install(source, skills=skills, name_override=name, dry_run=True)
        if not res.get("ok"):
            return "❌ 预览失败:\n%s" % (res.get("text") or "")
        return _preview_hint(res.get("text") or "")

    verdict, reason = _authorized(source, "WCHAT_ALLOW_SKILL_INSTALL")
    if verdict == "deny":
        _audit("auto_deny", action="install", source=source, reason=reason)
        return _deny_text("install", reason)
    if _QUOTA_USED[0] >= _quota():
        _audit("quota", action="install", source=source, used=_QUOTA_USED[0],
               quota=_quota())
        return ("[SKILL] 本会话安装次数已达上限(%d 次,AUTO_MAX_INSTALLS)。\n"
                "要让用户自己装: wchat skills add <来源> --all --yes。" % _quota())
    if verdict == "ask" and not _confirm_available():
        _audit("no_tty", action="install", source=source)
        return _deny_text("install", "非交互环境,没有人能确认")

    _REASON[0] = ""
    # ⚠ 只有 `ask` 才要人确认。授权通过 / auto 点名过的**绝不能再问一遍**。
    _confirm = _confirm_and_record if verdict == "ask" else None
    res = SI.preview_and_install(source, skills=skills, name_override=name,
                                 dry_run=False, confirm=_confirm)
    return _finish_install(res, source, verdict, "install")


def _finish_install(res, source, verdict, action):
    """install/update 共用的收尾:落盘结果 → 文案 + 审计。"""
    stage = res.get("stage")
    if stage == "rejected":
        why = _REASON[0] or "human_no"
        _audit(why, action=action, source=source)
        if why == "no_tty":
            return _deny_text(action, "非交互环境,没有人能确认")
        return ("用户拒绝%s(来源: %s)。已取消,未改动任何文件。\n"
                "如果用户改主意,让他自己跑 wchat skills %s;不要在无人确认的情况下重试。"
                % ("更新" if action == "update" else "安装", source,
                   "add" if action == "install" else "add"))
    if stage != "installed":
        _audit("failed", action=action, source=source)
        return ("❌ %s未完成(来源: %s):\n%s\n"
                "可选:换来源重试;多技能来源用 skills 指定;或让用户跑 "
                "wchat skills add 看完整 CLI 提示。"
                % ("更新" if action == "update" else "安装", source,
                   res.get("text") or ""))
    ok_names = [(lbl, dest) for lbl, dest, _b in (res.get("installed") or [])]
    bad = res.get("bad") or []
    if ok_names:
        _QUOTA_USED[0] += 1
    _audit("auto_allow" if verdict == "allow" else "human_yes", action=action,
           source=source, commit=res.get("commit") or "",
           installed=[os.path.basename(d.rstrip("/")) for _l, d in ok_names],
           skipped=len(bad))
    text = res.get("text") or ""
    tail = _installed_tail(res, action)
    if tail:
        text = text.rstrip("\n") + "\n" + tail
    if bad:
        text += "\n⚠ 有 %d 个技能被跳过(原因见上),其余已装好。" % len(bad)
    return text


# ─────────────────────────────────────────────────── 写动作:update
def _do_update(a):
    from wchat_py import skillinstall as SI

    name = str(a.get("skill") or a.get("name") or "").strip()
    if not name:
        return ("错误:update 需要 skill(要更新的技能名)。先用 action=list 看已装技能。")
    d = _skill_dest(name)
    if not d:
        return "错误:技能 %r 不存在。先用 action=list 看已装技能。" % name
    m = _meta(d)
    if m is None:
        return ("技能 %s 是**随包 / 手写的**(没有 .source.json),没有可更新的来源。\n"
                "模型不能改它 —— 要改请让用户自己处理。" % name)
    source = m.get("source") or ""
    if not source:
        return "错误:技能 %s 的 .source.json 里没有来源记录,无法更新。" % name

    ch, ad, ms = _local_changes(d)
    dirty = ch + ad + ms

    verdict, reason = _authorized(source, "WCHAT_ALLOW_SKILL_INSTALL")
    if verdict == "deny":
        _audit("auto_deny", action="update", source=source, skill=name, reason=reason)
        return _deny_text("update", reason)
    if _QUOTA_USED[0] >= _quota():
        _audit("quota", action="update", source=source, skill=name)
        return ("[SKILL] 本会话安装/更新次数已达上限(%d 次,AUTO_MAX_INSTALLS)。"
                % _quota())

    # ── 本地改动:把口子留给用户选(不静默覆盖,也不一刀切拒) ──
    need_ask = bool(dirty)
    if not _confirm_available():
        if need_ask or verdict == "ask":
            _audit("no_tty", action="update", source=source, skill=name)
            return _deny_text("update", "非交互环境,没有人能确认")
        # 授权来源 + 无本地改动:无人值守也可以更新(这是最安全的形状)
    if need_ask:
        _REASON[0] = ""
        _which = "\n".join(["  - %s" % x for x in dirty[:10]])
        if len(dirty) > 10:
            _which += "\n  - …(共 %d 个)" % len(dirty)
        ok = _ask_human(
            "更新技能:本地有改动",
            "技能 %s 有 **%d 个文件被本地改过**(来源 %s):\n%s\n\n"
            "继续更新会用来源里的版本覆盖它们;旧目录会另存为 .bak-%s-<时间戳> 备份,"
            "改过的内容不会凭空消失,但不会再是当前版本。"
            % (name, len(dirty), source, _which, name),
            ask="是否覆盖")
        if not ok:
            why = _REASON[0] or "human_no"
            _audit(why, action="update", source=source, skill=name, dirty=len(dirty))
            if why == "no_tty":
                return _deny_text("update", "非交互环境,没有人能确认")
            return ("已取消更新 %s(来源: %s):本地有 %d 个文件改动,用户选择保留。"
                    "未改动任何文件。\n"
                    "如果用户想保留自己的改动,可以继续用当前版本;"
                    "要放弃改动再更新,请他明确要求。" % (name, source, len(dirty)))

    _REASON[0] = ""
    # 无本地改动 + 非 ask ⇒ 不需要再问。有改动时人**已经**在上面那一问里表态了。
    _confirm = _confirm_and_record if (verdict == "ask" and not need_ask) else None
    # `only_names` 是必须的:多技能来源里只更新**这一个**,不能把同来源的其余技能
    # 一起覆盖(`force=True` 会逐个盖过去)。
    res = SI.preview_and_install(source, dry_run=False, force=True,
                                 confirm=_confirm, only_names=[name],
                                 excludes=(m.get("exclude") or ()))
    return _finish_install(res, source, verdict, "update")


# ─────────────────────────────────────────────────── 写动作:remove
def _do_remove(a):
    name = str(a.get("skill") or a.get("name") or "").strip()
    if not name:
        return ("错误:remove 需要 skill(要删的技能名)。先用 action=list 看已装技能。\n"
                "注意:只能删通过 install 装进来的(有 .source.json 的);"
                "随包/手写的技能不归模型管。")
    d = _skill_dest(name)
    if not d:
        return "错误:技能 %r 不存在。先用 action=list 看已装技能。" % name
    if _meta(d) is None:
        # 安全边界:随包技能(ct-home-layout 等)与用户手写的技能**一律不许模型删**。
        # 这是本项目丢过 5 个技能文件的那类资产,而它们没有 .source.json 做记账。
        return ("✗ 拒绝删除 %s:它是**随包 / 手写的**技能(没有 .source.json),"
                "**不是第三方安装的**,不归模型管。\n"
                "  这类技能只由用户自己决定去留:请让他执行 wchat skills remove %s,"
                "或自己删 ~/.ct/skills/%s。\n"
                "  原因:随包技能是产品的一部分,手写技能是用户自己的资产;"
                "两者都没有来源记账可核对,删了也没法重装回来。"
                % (name, name, name))

    verdict, reason = _authorized(name, "WCHAT_ALLOW_SKILL_REMOVE")
    if verdict == "deny":
        _audit("auto_deny", action="remove", skill=name, reason=reason)
        return _deny_text("remove", reason)
    # remove 是破坏性的:未授权时非 auto 也要人确认(不能"列个名字就删")。
    # 已授权(`--allow-skill-remove` 点过名)则免确认 —— 与 install 同一条纪律:
    # 授权是启动时人给的一次性背书,不是每次都要再问一遍。
    if verdict == "ask":
        if not _confirm_available():
            _audit("no_tty", action="remove", skill=name)
            return _deny_text("remove", "非交互环境,没有人能确认")
        _REASON[0] = ""
        ok = _ask_human("删除技能", "即将把技能 %s 移进 .trash(不真删,可恢复)。"
                        % name, ask="是否删除")
        if not ok:
            _audit(_REASON[0] or "human_no", action="remove", skill=name)
            return "已取消删除 %s,未改动任何文件。" % name

    root = _home()
    trash = os.path.join(root, ".trash")
    try:
        os.makedirs(trash, exist_ok=True)
        import datetime as _dt
        ts = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        tgt = os.path.join(trash, "%s-%s" % (name, ts))
        os.rename(d, tgt)
    except OSError as e:
        _audit("failed", action="remove", skill=name)
        return "❌ 删除失败: %s(未改动)" % e
    _audit("auto_allow" if verdict == "allow" else "human_yes", action="remove", skill=name)
    return ("✅ 已移出技能 %s(不真删)\n"
            "  从: %s\n  到: %s\n"
            "  恢复: mv %s %s\n"
            "  可用技能列表下次会话生效。"
            % (name, d, tgt, tgt, d))


# ─────────────────────────────────────────────────── 主入口
def run(args):
    """`skill` 工具的实现。返回**回给模型的文本**(不 print 最终结果)。"""
    a = args if isinstance(args, dict) else {}
    action = str(a.get("action") or "").strip().lower()
    if action not in ACTIONS:
        return ("错误:action 必须是 %s 之一(收到 %r)。\n"
                "  · list   —— 看已装技能(不需要授权)\n"
                "  · info   —— 看单个技能详情与本地改动\n"
                "  · install —— 装(默认只预览)\n"
                "  · update —— 按记的来源更新(本地有改动会先问人)\n"
                "  · remove —— 移进 .trash(需单独授权)"
                % ("/".join(ACTIONS), action or "(空)"))
    if action == "list":
        return _do_list()
    if action == "info":
        return _do_info(str(a.get("skill") or a.get("name") or "").strip())
    if action == "install":
        return _do_install(a)
    if action == "update":
        return _do_update(a)
    return _do_remove(a)


if __name__ == "__main__":                       # 便于手工冒烟
    sys.stdout.write(run(json.loads(sys.argv[1] if len(sys.argv) > 1 else "{}")) + "\n")