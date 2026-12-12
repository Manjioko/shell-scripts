#!/usr/bin/env python3
"""skill_tool —— 把 `wchat skills add` 的能力**下放给模型**(工具名 `skill_install`)。

## 为什么要有它

模型原来只能走 `run_shell_command` 跑 `wchat skills add <来源> --all --yes`:
人只被问一句"是否执行这条命令",看不到来源 / commit / 文件数 / 体积 / 依赖 / 描述预算,
也没有专用审计。实测该命令**不撞任何硬墙**(H14 只认包管理器动词) —— 这条野路一直是敞开的。
这里把它收进正规入口,与 `mcp_admin` 收编"模型自己跑 npx mcporter"同一个动机。

## 三道护栏必须在**本模块内**,不能指望硬墙

`hardwall` / `_path_guard` 只在 `run_shell_command` 与文件工具里跑;工具路线**绕过**它们。
所以:

1. **授权是启动时一次批好**(`--allow-skill-install`),模型不能在会话里自己加 ——
   与 `--allow-write` / `--allow-install` 同一条纪律。auto 档未点名 = 拒。
2. **默认 `dry_run`**:模型不显式传 `false` 就只预览。落盘还要过一道
   `confirm_block`(逐字 yes;非交互 fail-closed)。
3. **每次放行/拒绝都写审计**(`kind=skill_install`),含来源与 verdict。

## 明确不做的事(每条都对应一条既有纪律)

· **不给 `force`** —— 静默覆盖会毁掉用户手改过的技能(`~/.ct/skills` 丢过 5 个文件,
  见 skill `ct-home-layout`)。
· **不执行仓库里的任何代码、不装依赖** —— 沿用 `skillinstall` 的"只 clone / 只 copytree"。
· **装完不重建 system** —— tools/system 在请求体最前面,改一个字节就废掉整段前缀缓存
  (`mcp_bridge` 记过一次 314 万全价 token 的教训)。所以:本会话靠 `read_skill`
  (按目录名找文件)立即可读,**可用技能列表下次会话生效**,返回文案如实说明。
"""
from __future__ import annotations

import os
import re
import sys

# 本会话已落盘的次数(配额)。进程内计数:与 bash 的 AUTO_MAX_INSTALLS 同语义
# (它是 shell 变量,重开会话清零)。
_QUOTA_USED = [0]

# `_confirm_and_record` 把"为什么没批"带回来给 run() 写审计。
# 用一个单元素 list 传值,是因为 confirm 回调的签名被 preview_and_install 固定成
# `confirm(text) -> bool`,不能返回别的东西。
_REASON = [""]


def reset_quota():
    """清空本会话配额计数(测试与"换会话"复用同一进程时用)。"""
    _QUOTA_USED[0] = 0


def _quota():
    try:
        return int(os.environ.get("AUTO_MAX_INSTALLS", "5"))
    except (TypeError, ValueError):
        return 5


def _audit(verdict, **fields):
    """落一条审计。失败不抛(审计不该把功能打死),但绝不静默 —— 调用点都在。"""
    try:
        from wchat_py import audit as _au
        _au.record(os.environ.get("AUTO_AUDIT_LOG", ""), "skill_install",
                   rule="SKILL_INSTALL", verdict=verdict, **fields)
    except Exception:
        pass


# ─────────────────────────────────────────────────── 来源归一与授权匹配
def _norm_source(s):
    """归一化来源,用于**点名匹配**(不是用于 fetch —— fetch 仍走 parse_source)。

    · URL:去查询串/锚点、去尾斜杠、去 `.git`、域名部分大小写不敏感(整体 lower);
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


def _authorized(src):
    """返回 (verdict, reason)。verdict ∈ `allow` / `deny` / `ask`。

    `ask` = 非 auto 档且未点名:交给人逐字确认(不直接拒,但也不自动放行)。
    """
    raw = os.environ.get("WCHAT_ALLOW_SKILL_INSTALL") or ""
    toks = [x for x in raw.replace(",", " ").split() if x]
    if _source_matches(src, toks):
        return "allow", "已授权来源"
    if os.environ.get("AUTO_MODE") in ("full", "sandbox", "read"):
        return "deny", "auto 档未点名该来源"
    return "ask", ""


# ─────────────────────────────────────────────────── 文案
def _deny_text(reason):
    """拒绝文案。**必须堵住绕路** —— 否则模型会转头去 shell 白烧两轮。"""
    return ("[SKILL_INSTALL] 未授权安装技能(%s)。\n"
            "替代:\n"
            "  · 请用户自己执行: wchat skills add <来源> --all --yes\n"
            "  · 或重启 wchat 时加 --allow-skill-install <来源>(点过名才免逐字确认)\n"
            "不要改用 run_shell_command 跑 wchat skills add —— 那条路没有预览、"
            "没有专用审计,而且会再弹一次确认。" % (reason or "未授权"))


def _preview_hint(text):
    """预览尾巴:告诉模型下一步该做什么(它是"想做事"的时候才读工具结果)。"""
    return (text.rstrip("\n") + "\n"
            "▶ 以上为预览,**未落盘**。请把这段原样转述给用户并请他确认;"
            "得到明确同意后再用同一个 source 传 dry_run=false 安装。")


def _installed_tail(res):
    """落盘后的补充说明:生效时机 / 撤销 / 注入预算。"""
    names = [os.path.basename(d.rstrip("/")) for _l, d, _b in (res.get("installed") or [])]
    out = []
    if names:
        out.append("本会话可直接 read_skill(%s) 读全文(按目录名找文件);"
                   "可用技能列表**下次会话**生效。"
                   % "、".join('"%s"' % n for n in names))
        out.append("撤销: wchat skills remove <名字>(移进 .trash,不删除)")
    try:
        mi = int(os.environ.get("SKILL_MAX_INJECT", "15"))
    except (TypeError, ValueError):
        mi = 15
    try:
        from wchat_py import skill as _sk
        from wchat_py.skillinstall import skills_home
        cur = _sk.scan_skills(skills_home(), str(mi), os.environ.get("SKILL_DESC_MAX", "200"),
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
    那是把无人值守当成有人签字。所以这一层先挡,`_confirm_and_record` 里再兜一次。
    """
    try:
        from wchat_py import render as _r
        if _r._CONFIRM_HOOK[0] is not None:
            return True
    except Exception:
        pass
    return sys.stdin.isatty()


def _confirm_and_record(text):
    """把预览摊给人看,然后要求**逐字 yes**。返回是否批准;原因写进 `_REASON`。"""
    sys.stdout.write(text.rstrip("\n") + "\n")
    sys.stdout.flush()
    # 先判 tty:TUI 用弹窗(`_CONFIRM_HOOK`),普通终端用 readline。
    # 非 tty 且没有弹窗钩子 = 没有人能回答 ⇒ fail-closed(与 skillinstall._ask 同口径)。
    # 只看 isatty 不够:**管道喂 yes** 会让 readline 读到 "yes" 从而"批准",
    # 那是把无人值守当成了有人签字。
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
    # strict=True:装进来的是一段会常驻上下文、模型**可能照着执行**的第三方文本,
    # 比"执行一条命令"更该逐字确认。
    ok = confirm_block("安装第三方技能(来源见上)", strict=True, ask="是否安装")
    _REASON[0] = "human_yes" if ok else "human_no"
    return ok


def _as_bool(v, default=True):
    """`dry_run` 宽容解析:模型偶尔会传字符串 "false"。"""
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() not in ("false", "0", "no", "off", "")


# ─────────────────────────────────────────────────── 主入口
def run(args):
    """`skill_install` 工具的实现。返回**回给模型的文本**(不 print 最终结果)。"""
    from wchat_py import skillinstall as SI

    a = args if isinstance(args, dict) else {}
    source = str(a.get("source") or "").strip()
    if not source:
        return ("错误:source 不能为空。用法: source 填 owner/repo、https URL、"
                "本地目录或 .zip/.tar.gz 路径;多技能来源再用 skills 指定装哪些。")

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

    # ── 落盘:授权 → 配额 → (人确认) → 落盘 ──
    verdict, reason = _authorized(source)
    if verdict == "deny":
        _audit("auto_deny", source=source, reason=reason)
        return _deny_text(reason)
    if _QUOTA_USED[0] >= _quota():
        _audit("quota", source=source, used=_QUOTA_USED[0], quota=_quota())
        return ("[SKILL_INSTALL] 本会话安装次数已达上限(%d 次,AUTO_MAX_INSTALLS)。\n"
                "要让用户自己装: wchat skills add <来源> --all --yes。"
                % _quota())

    _REASON[0] = ""
    # `ask`(非 auto 且未点名)要人逐字确认。先判"有没有人能回答":
    # 非交互就直接拒(且**不打印预览** —— 没人看,打印只是噪音)。
    if verdict == "ask" and not _confirm_available():
        _audit("no_tty", source=source)
        return _deny_text("非交互环境,没有人能确认")

    # ⚠ 只有 `ask` 才要人确认。授权通过 / auto 点名过的
    # **绝不能再问一遍** —— 否则每次安装都要人点两次,与"启动时一次批好"的纪律冲突
    # (master 在硬墙人工批过后也有同款坑:`hd_approved` 挡住第二次询问)。
    _confirm = _confirm_and_record if verdict == "ask" else None
    res = SI.preview_and_install(source, skills=skills, name_override=name,
                                 dry_run=False, confirm=_confirm)
    stage = res.get("stage")

    if stage == "rejected":
        why = _REASON[0] or "human_no"
        _audit(why, source=source)
        if why == "no_tty":
            return _deny_text("非交互环境,没有人能确认")
        return "用户拒绝安装(来源: %s)。已取消,未改动任何文件。\n" \
               "如果用户改主意,让他自己跑 wchat skills add;不要在无人确认的情况下重试。" % source

    if stage != "installed":
        # 来源解析/发现/校验没过:把原因原样给模型,并指出替代动作
        _audit("failed", source=source)
        return ("❌ 安装未完成(来源: %s):\n%s\n"
                "可选:换来源重试;多技能来源用 skills 指定;或让用户跑 "
                "wchat skills add 看完整 CLI 提示。" % (source, res.get("text") or ""))

    ok_names = [(lbl, dest) for lbl, dest, _b in (res.get("installed") or [])]
    bad = res.get("bad") or []
    if ok_names:
        _QUOTA_USED[0] += 1
    _audit("auto_allow" if verdict == "allow" else "human_yes",
           source=source, commit=res.get("commit") or "",
           installed=[os.path.basename(d.rstrip("/")) for _l, d in ok_names],
           skipped=len(bad))
    text = res.get("text") or ""
    tail = _installed_tail(res)
    if tail:
        text = text.rstrip("\n") + "\n" + tail
    if bad:
        text += "\n⚠ 有 %d 个技能被跳过(原因见上),其余已装好。" % len(bad)
    return text


if __name__ == "__main__":                       # 便于手工冒烟
    import json as _json
    sys.stdout.write(run(_json.loads(sys.argv[1] if len(sys.argv) > 1 else "{}")) + "\n")