#!/usr/bin/env python3
"""授权账本与路径裁决:会话内的"人已经批过什么"该记在哪、怎么判。

三套账本(都由本模块独占,别在别处另起一份):
  · `_GRANTED_PATHS`  人工放行过的**路径**(带墙判据过滤,mode 是 r/rw);
  · `_ALLOW_RW`       启动参数 `--allow-write` 的白名单;
  · `_APPROVED_CMDS`  本会话人工批过的**命令**(折叠空白后比对)。

为什么要独立成模块:这三样是"安全状态",它们被 `cli`(审批链)、`repl`(Ctrl-F 选文件
后授权)、`toolrun`(执行前查)三方共享。历史上它们散在 `cli` 的模块全局里,谁都可能
顺手 add 一条 —— 授权面因此缺少单一出处。搬到这里之后,**写入口只有 `_grant_path`**。
"""
import os
import sys


_GRANTED_PATHS = set()


_ALLOW_RW = []

# 本会话内"人已经批过的命令"(折叠空白后比对)。
# 为什么需要:master 在人工确认后会把影响的外部路径记账(shell_note_grants),
# 于是同一类操作不再反复问人;迁移时只搬了判定没搬记账,现象是**同一条命令**
# 每执行一次就弹一次确认(实测同一晚被问 4 次)。这里补上"命令级"的记账,
# 与路径级(_GRANTED_PATHS)互补。
_APPROVED_CMDS = set()


def _cmd_key(cmd):
    """命令的会话内身份:折叠空白。**不做**语义归一(不改 argv/不忽略参数),
    改一个字符就是另一条命令 —— 缓存必须保守。"""
    import re as _re
    return _re.sub(r"\s+", " ", (cmd or "").strip())


def _grant_path(p, mode):
    """把一条已获人工放行的路径记进会话名单(带墙判据过滤,对齐 master shell_note_grants)。

    三条约束(每条都来自实测):
      · 只记绝对路径;`/`、`$HOME`、`/dev/*` 这类过宽目标不记;
      · 墙判据能拦的**不记**(记了也白记,而且会让名单看起来比实际宽);
      · 已覆盖的不重复堆条目。
    """
    from wchat_py import pathrule as _pr
    home = os.path.realpath(os.environ.get("HOME") or "")
    root = os.path.realpath(os.environ.get("WORK_ROOT") or os.getcwd())
    p = (p or "").strip().strip("'\"")
    p = p.replace("${HOME}", home).replace("$HOME", home)
    if p.startswith("~"):
        p = os.path.expanduser(p)
    if not p.startswith("/"):
        return
    p = os.path.realpath(p)
    if p in ("/", home) or p.startswith("/dev/"):
        return
    if root and (p == root or p.startswith(root + "/")):
        return
    try:
        _res = _pr.hard_deny_path(p, "rw" if mode == "rw" else "r", "",
                                  home, root, list(_pr.CRED_SUBDIRS), [], [])
        if (_res or {}).get("rule"):
            return
    except Exception:
        return          # 墙判据不可用就不记账(fail-closed:绝不把没验过的路径发出去)
    for _m, _b in _GRANTED_PATHS:
        if _m == mode or (_m == "rw" and mode == "r"):
            if p == _b or p.startswith(_b + "/"):
                return
    _GRANTED_PATHS.add((mode, p))


def _note_path_grants(cmd, mode="rw"):
    """人工放行一条 shell 命令后,把它碰到的**外部**路径记账(对齐 master shell_note_grants)。

    只看两类目标:命令里出现的绝对路径词(读)、以及写动词的写目标(读写)。
    相对路径/URL/选项/命令替换一律跳过 —— 猜错方向等于自己给自己发授权。
    """
    try:
        from wchat_py import hd as _hd, hd_re as _R
        words = _hd.split_words(cmd or "").get("words") or []
    except Exception:
        words, _hd, _R = [], None, None
    for w in words:
        w = (w or "").strip()
        if not w or w.startswith("-") or "=" in w:
            continue
        if "://" in w or "$(" in w or "`" in w:
            continue
        if w.startswith("/") or w.startswith("~") or w.startswith("$HOME") or w.startswith("${HOME}"):
            _grant_path(w, "r")
    if _hd is not None:
        try:
            wt = _hd.write_targets(cmd or "", _R.hd_re_write_verb)
        except Exception:
            wt = ""
        for line in (wt or "").splitlines():
            _grant_path(line, "rw")


def _show_path(path):
    """确认/拒绝提示里的路径:家目录缩成 `~`,其余原样(保留用户/模型写出来的形态)。"""
    p = str(path or "")
    home = os.path.expanduser("~").rstrip("/")
    if home and home != "/" and (p == home or p.startswith(home + "/")):
        return "~" + p[len(home):]
    return p


def _tmp_prefixes():
    """给 pathrule 的临时前缀:含真实 TMPDIR 与字面量(跨平台)。"""
    vals = []
    try:
        import tempfile as _tf
        cands = [os.environ.get("TMPDIR", ""), _tf.gettempdir()]
    except Exception:
        cands = [os.environ.get("TMPDIR", "")]
    for t in list(cands) + ["/tmp", "/private/tmp", "/var/tmp", "/dev/shm"]:
        if not t:
            continue
        try:
            rp = os.path.realpath(t)
        except OSError:
            rp = t
        if rp and rp not in vals:
            vals.append(rp)
    return vals


def _path_guard(path, mode, purpose=""):
    """工作目录外访问闸(对应 bash path_access):返回 None=放行, 字符串=拒绝原因。

    裁决统一走 `pathrule.hard_deny_path`(与 shell H12 / 文件工具同一份 P1–P3 口径):
      · P1 凭据(含 .gnupg/.config/gh/.git-credentials/.pypirc/他人家/系统凭据)永不放开;
      · P2 系统路径/主目录隐藏配置写入非 auto 须逐字 yes(auto 直接拒);
      · WORK_ROOT==HOME 时不再把 `~` 下全部文件当"工作目录内"直接放行。
    """
    if not path:
        return None
    purpose = str(purpose or "").strip()
    p = os.path.realpath(os.path.expanduser(path))
    root = os.path.realpath(os.environ.get("WORK_ROOT") or os.getcwd())
    home = os.path.realpath(os.environ.get("HOME") or "")
    from wchat_py.auto_enable import current_mode
    auto_mode = current_mode()
    auto = auto_mode in ("read", "sandbox", "full")
    from wchat_py import pathrule as _pr
    from wchat_py.render import confirm_block, reject_line

    def under(x, r):
        r = r.rstrip("/")
        return bool(r) and (x == r or x.startswith(r + "/"))

    _tmp_list = _tmp_prefixes()
    _tmps = set(_tmp_list) | {"/tmp", "/private/tmp", "/var/tmp"}
    _cls = {}
    try:
        _cls = _pr.hard_deny_path(
            p, "rw" if mode == "rw" else "r", auto_mode, home, root,
            list(_pr.CRED_SUBDIRS), _tmp_list, list(_ALLOW_RW)) or {}
    except Exception:
        # 判据不可用 → fail-closed:凭据路径仍按 P1,其余交人工确认
        try:
            _cls = _pr.hard_deny_path(
                p, "rw" if mode == "rw" else "r", "", home, root,
                list(_pr.CRED_SUBDIRS), _tmp_list, []) or {}
        except Exception:
            _cls = {"rule": "P1", "msg": "路径裁决组件不可用"}
    _rule = str(_cls.get("rule") or "")
    _act = "写" if mode == "rw" else "读"
    _act_word = "写入" if mode == "rw" else "读取"
    _show = _show_path(path)

    def _audit_decision(rule, decision):
        from wchat_py import audit as _au
        _au.record(os.environ.get("AUTO_AUDIT_LOG", ""), "path", rule=rule,
                   decision=decision, path=path, purpose=purpose)

    def _deny_status(rule):
        _audit_decision(rule, "auto_deny")
        # 拒绝只给"哪条规则 + 命中的路径",不回显处置建议(那是给模型的)。
        # 与硬墙拒绝、人工确认块同一个形状(render.reject_line)。
        reject_line("⛔ 越界%s被硬墙拒绝(%s)" % (_act, rule), mark=_show)

    if _rule:
        if auto:
            _deny_status(_rule)
            if _rule == "P1":
                _why = "凭据/会话数据路径不可访问"
            elif _rule == "P2":
                _why = "受保护的系统/主目录路径不可写入"
            elif _rule == "LINK":
                _why = "符号链接指向工作目录外"
            else:
                _why = "工作目录外写入被拒绝(不在 --allow-write 名单或当前档位不允许)"
            return ("错误:%s被拒绝[硬墙 %s]:%s。这不是用户拒绝,是代码级红线,"
                    "换方案继续,不要改写路径重试同一目标。" % (_act, _rule, _why))
        # 非 auto:P1/P2/LINK 与凭据/系统路径同一档,必须逐字 yes
        if not confirm_block("高危路径 · %s" % _act_word, mark=_show,
                             strict=True, ask="是否允许%s此路径" % _act_word):
            _audit_decision(_rule, "human_deny")
            return "用户拒绝访问: %s" % path
        _audit_decision(_rule, "human_allow")
        return None
    # pathrule 无规则:工作目录内/临时目录(仍保留原来的快路径)
    if under(p, root) or any(under(p, t) for t in _tmps if t):
        return None
    if auto:
        if mode == "r":
            _audit_decision("", "auto_allow")
            return None
        if auto_mode == "full":
            for _a in _ALLOW_RW:
                if under(p, _a):
                    return None
        # 理论上 pathrule 已给出 P3;这里兜底也按 P3 拒绝
        _deny_status("P3")
        return ("错误:%s被拒绝[硬墙 P3]:工作目录外写入被拒绝(不在 --allow-write 名单"
                "或当前档位不允许)。这不是用户拒绝,是代码级红线,换方案继续,"
                "不要改写路径重试同一目标。" % _act)
    for _m, _base in _GRANTED_PATHS:
        if _m == mode or (_m == "rw" and mode == "r"):
            if under(p, _base):
                return None
    if not confirm_block("工作目录外 · %s" % _act_word, mark=_show,
                         strict=False, ask="是否允许%s此路径" % _act_word):
        reject_line("⛔ 用户拒绝%s" % _act, mark=_show)
        _audit_decision("OUT", "human_deny")
        return "用户拒绝访问工作目录外文件: %s" % path
    _audit_decision("OUT", "human_allow")
    # 记账要在**拿到许可之后**,而且记的是实际被问的那条路径(不是 key:
    # 旧实现这里写的是未定义变量 `key`,NameError 一抛,授权永远记不上,
    # 于是同一个目录每次访问都要再问人 —— 这就是"多次授权"的来源之一)。
    _grant_path(p, "rw" if mode == "rw" else "r")
    return None
