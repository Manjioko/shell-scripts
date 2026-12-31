#!/usr/bin/env python3
"""hard_deny_cmd 的 Python 移植（B 阶段第 2 步，风险 1）。

第一版目标：**rule/soft parity**（与 tests/hdcmd_baseline.tsv 对齐），消息文案次之。
规则顺序照 bash（wchat.sh 4727–4937）：H1→H9、H13、H14、H10、H11、H12(auto)。
谓词全部复用已收口的 Python：hd_re（正则）、hd（mask_readonly/mask_msg/mask_search_pat 等）。
"""
import json
import os
import re
import shlex

from wchat_py import hd
from wchat_py import hd_re as R

_ASCII = re.ASCII

# 系统路径前缀（与 bash hd_re_sys_redirect 的目标集对齐；**不含** var/tmp 等可写临时区）
_SYS_PATH = re.compile(
    r"^/(?:etc|usr|bin|sbin|System|Library|Applications|proc|sys|run|boot|lib|lib64|root|srv|media|mnt"
    r"|private/(?:etc|usr|bin|sbin|System|Library|var/root|var/log|var/spool/cron|var/db|"
    r"Applications|proc|sys|run|boot|lib|lib64|root|srv|media|mnt)"
    r"|var/(?:root|log|spool/cron|db))(/|$)")

# H8:系统服务级的停止/重启(文档写明含 systemctl stop;旧实现只认电源词)
_H8_EXTRA_RE = re.compile(
    r"(^|[ \t\n\r\f\v;&|])systemctl[ \t\n\r\f\v]+"
    r"(stop|restart|poweroff|halt|reboot|disable|mask|isolate|rescue|emergency)"
    r"([ \t\n\r\f\v]|$)", _ASCII)
# H13:写目标不可解析的注册表式/全局配置动作(与 bash oracle 的 hd_re_opaque_write 对齐;
# 旧 Python 版本只抄了前半段,漏了 security add-/delete-、tccutil、installer -pkg、
# profiles、softwareupdate、git config --worktree/--file、codesign --sign 等)
_H13_RE = re.compile(
    r"(defaults[ \t\n\r\f\v]+(write|delete|read\[)"
    r"|plutil[ \t\n\r\f\v]+(-replace|-insert|-remove|-convert)"
    r"|launchctl[ \t\n\r\f\v]+(load|unload|bootstrap|bootout|kickstart|enable|disable)"
    r"|osascript"
    r"|sqlite3[ \t\n\r\f\v].*(update|delete|insert|drop|alter|create|vacuum|attach)"
    r"|git[ \t\n\r\f\v]+config[ \t\n\r\f\v].*(--global|--system|--worktree|--file|-f[ \t\n\r\f\v])"
    r"|security[ \t\n\r\f\v]+(?:(add-|delete-|modify-)[A-Za-z0-9_-]+|set-keychain-settings|create-keychain)"
    r"|networksetup"
    r"|softwareupdate[ \t\n\r\f\v]+(-i|--install)"
    r"|installer[ \t\n\r\f\v]+-pkg"
    r"|profiles[ \t\n\r\f\v]+(install|remove)"
    r"|tccutil[ \t\n\r\f\v]+reset"
    r"|htpasswd"
    r"|codesign[ \t\n\r\f\v].*(--sign|-s)"
    r"|xattr[ \t\n\r\f\v]+(-w|-d|--delete|--set))"
    r"([ \t\n\r\f\v]|$)", _ASCII)
# H14 换源判定(与 bash oracle hd_re_regsrc 对齐):旧 Python 漏了 -i file:、
# --pypi-url/--default-registry、npm config set registry、引号形式与 *_EXTRA_INDEX_URL 等
_H14_REGSRC_RE = re.compile(
    r"--(?:registry|index-url|extra-index-url|find-links|pypi-url|default-registry)(?:[ \t=]|$)"
    r"|(?:^|[ \t])-i[ \t]+[\"'_]?(?:https?:|file:)"
    r"|(?:PIP_INDEX_URL|PIP_EXTRA_INDEX_URL|NPM_CONFIG_REGISTRY|YARN_REGISTRY)="
    r"|npm[ \t]+config[ \t]+set[ \t]+registry"
    r"|brew[ \t]+tap[ \t]+https?://", _ASCII)
_H14_HIT_RE = re.compile(
    r"--(?:registry|index-url|extra-index-url|find-links|pypi-url|default-registry)"
    r"(?:[ \t=]+[\"']?[^\s\"';|&]+[\"']?)?"
    r"|(?:^|[ \t])-i[ \t]+[\"']?[^\s\"';|&]+[\"']?"
    r"|(?:PIP_INDEX_URL|PIP_EXTRA_INDEX_URL|NPM_CONFIG_REGISTRY|YARN_REGISTRY)=[^\s;&|]+"
    r"|npm[ \t]+config[ \t]+set[ \t]+registry(?:[ \t]+[^\s;&|]+)?"
    r"|brew[ \t]+tap[ \t]+https?://[^\s;&|]+", _ASCII)


def _m(name, text):
    pat = getattr(R, name)
    return re.search(pat, text, _ASCII) is not None


def _recheck(c, maskfn, names):
    """bash hd_recheck：把只读动词的引号参数脱敏后再匹；仍匹 = 命中（返回 True=照拒）。"""
    try:
        masked = maskfn(c)
    except Exception:
        return True  # 辅助缺席 = 视为仍命中（fail-closed）
    return any(_m(n, masked) for n in names)


def _redir_targets_all_clean(s):
    """bash hd_redir_targets_all_clean：每个 > 的目标都能证明是干净绝对非 dot 路径才 True。"""
    while ">" in s:
        rest = s.split(">", 1)[1]
        if rest.startswith(">"):
            rest = rest[1:]
        s = rest
        rest = rest.lstrip()
        if not rest:
            return False
        if rest.startswith('"'):
            rest = rest[1:]
            if '"' not in rest:
                return False
            tgt = rest.split('"', 1)[0]
        elif rest.startswith("'"):
            rest = rest[1:]
            if "'" not in rest:
                return False
            tgt = rest.split("'", 1)[0]
        else:
            tgt = re.split(r"[ \t;&|<>()']", rest, 1)[0]
        if not tgt:
            return False
        if not tgt.startswith("/") or "/." in tgt or "/.." in tgt or "//" in tgt or "~" in tgt:
            return False
    return True


def _mask_toolchain(s):
    """把 `$HOME/.ct/venv/...`(wchat 自带的 pip 解释器目录)**等长掩码**掉,用于 H5 的
    "dotfile 存在性"判定。原因(2026-11 实报误判):H5 的 dotfile 名单含 `.ct`,于是
    `~/.ct/venv/bin/python ...`(只是**运行解释器**)被当成"碰敏感 dotfile";再叠加脚本正文里的
    `>`(如 python 比较 `x>1`)被 `_has_write` 当成重定向,二者一与 → 纯只读探针脚本被误判 H5、
    且"命中"碎成 `1`/`,`。`venv` 是工具链目录、不是配置文件/凭据,掩掉它的**存在性**判定最外科:
    `.ct/config` / `.bashrc` 等真 dotfile 照常命中,`bash heredoc` 里的真重定向照常拦(本函数只掩
    `.ct/venv`,且只用于 dotfile 判定,不改 `_has_write`/规则本身)。
    """
    try:
        home = os.environ.get("HOME", "") or ""
        alts = [r"~", r"\$HOME", r"\$\{HOME\}"]
        if home:
            alts.append(re.escape(home))
        alts += [r"/Users/[^/\s]+", r"/home/[^/\s]+"]
        pat = r"(?:" + "|".join(alts) + r")/\.ct/venv"
        return re.sub(pat, lambda m: "x" * len(m.group(0)), s)
    except Exception:
        return s


# 把 `-c`/`--command` 后的串当**shell 代码**再解析的解释器名(`>` 在里头是真重定向,须保留)。
# 非 shell 语言(python/perl/...)的 `-c` 串里 `>` 只是语言比较,不是 shell 重定向。
_SHELL_C_RE = re.compile(
    r"(?:^|[\s;&|(])(?:sudo\s+|env\s+)?(?:[^\s;&|]*/)?(?:sh|bash|zsh|dash|ksh|ash|fish)\b"
    r"[^\s;&|]*\s+(?:-[A-Za-z]*c[A-Za-z]*|--command)\s*$")
# `[[ … ]]` / `(( … ))`(含 `$(( … ))` 的内层):这些上下文里 `>` 是**比较**,不是重定向。
_ARITH_RE = re.compile(r"\[\[[\s\S]*?\]\]|\(\([\s\S]*?\)\)")


# 只把**明确喂给非 shell 解释器**的 heredoc 正文当"非命令"(可安全掩掉)的解释器名。
# shell 自己(sh/bash/zsh/…)、数据 sink(cat/tee/…)以及判不准的喂入者**都不在此**——
# 它们的正文要保留参与判定(保守:宁可多拦,绝不放过 shell 会执行的 `>`)。数据 sink 另有
# `hd.noncode_payload` 先剥,不需要这里重复。
_NONSHELL_INTERP_RE = re.compile(
    r"(?:^|[\s;&|(])(?:sudo\s+)?(?:[^\s;&|]*/)?"
    r"(?:python[0-9.]*|pypy[0-9.]*|perl|ruby|node|nodejs|php|lua|rscript|deno|bun)\b", re.IGNORECASE)


def _heredoc_body_spans(c):
    """返回**明确喂给非 shell 解释器**(python/perl/ruby/node/… )的 heredoc 正文 [(start,end)} 区间。

    这类正文是脚本/数据输入,不是 shell 命令行 —— 里头的 `>`、`{}`、`#` 都不是 shell 语法。
    例:`python3 - <<'PY' … print(1>0); 'echo a > ~/.bashrc' … PY` 里的 `>` 只是 Python 代码/字符串。
    只认**明确非 shell 解释器**喂入;shell 自己(data sink、`sh <<EOF`)一律不掩(其正文会被 shell
    执行,`>` 是真重定向)。判不准也保留(保守:宁可多拦)。
    """
    spans = []
    off = 0
    tag = None
    inbody = False
    for line in c.split("\n"):
        if inbody:
            if line.lstrip(" \t") == tag:
                inbody = False
            else:
                spans.append((off, off + len(line)))
            off += len(line) + 1
            continue
        m = re.search(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?", line)
        if m and "<<<" not in line:
            if _NONSHELL_INTERP_RE.search(line[:m.start()]):
                tag = m.group(1)
                inbody = True
        off += len(line) + 1
    return spans


def _mask_non_shell_heredocs(c):
    """把喂给非 shell 解释器的 heredoc 正文**等长抹成空格**(保留行结构与坐标)。"""
    spans = _heredoc_body_spans(c)
    if not spans:
        return c
    out = list(c)
    n = len(out)
    for a, b in spans:
        for k in range(a, min(b, n)):
            out[k] = " "
    return "".join(out)


def _write_view(c):
    """把"**绝不可能是 shell 重定向**的 `>`"等长抹成空格,保留真重定向,供 H5 判写与提命中。

    背景(2026-11 实报):旧 `_has_write` 把**任何残留 `>`** 当重定向,于是
      `[[ $a > $b ]]`、`(( x > 1 ))`、引号内的 `>`(`grep 'x>y'`、`python3 -c "print(1>0)"`)、
      `awk '{print $1>$2}'`、非 shell heredoc 正文里的 `>`,
    全被当写 → 纯只读命令被误判 H5,且命中碎成 `1`/`>`/`$b` 这类垃圾(用户截图即此)。
    这里只抹**确定不是重定向**的 `>`;真重定向(含 `sh -c "…>…"` 里的)原样留着交给
    `_redir_targets_all_clean` 判目标。**等长替换**,保证 `_frag` 能用原坐标取目标。
    原则:判不准的一律当**真重定向**(不抹)—— 宁可多拦,绝不放过(漏拦 = 绕过)。
    """
    n = len(c)
    out = list(c)
    # 1) 非 shell heredoc 正文 → 整段抹空(数据,不是命令)
    for a, b in _heredoc_body_spans(c):
        for k in range(a, min(b, n)):
            out[k] = " "
    s = "".join(out)
    # 2) [[ ]] / (( )) 内 → 抹空(比较符,不是重定向)。区间用原文算,回写到同坐标。
    for m in _ARITH_RE.finditer(c):
        for k in range(m.start(), m.end()):
            out[k] = " "
    # 3) 逐字符扫:引号内的 `>` 抹掉(shell -c 串除外 —— 那是要执行的 shell 代码)
    i = 0
    q = ""
    qstart = -1
    while i < n:
        ch = c[i]
        if q:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == q:
                q = ""
                i += 1
                continue
            if ch == ">" and out[i] == ">" and not _SHELL_C_RE.search(c[:qstart]):
                out[i] = " "
            i += 1
            continue
        if ch in "\"'":
            q, qstart = ch, i
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            if c[i + 1] == ">" and out[i + 1] == ">":
                out[i + 1] = " "          # 转义的 \> 是字面量
            i += 2
            continue
        i += 1
    s = "".join(out)
    # 4) 去掉丢弃型 sink 与 fd 复制(与原口径一致;等长抹空保坐标)
    s = re.sub(R.hd_re_dev_sink, lambda mm: " " * len(mm.group(0)), s, flags=_ASCII)
    s = re.sub(r"[0-9]+>&[0-9-]|>&[0-9-]", lambda mm: " " * len(mm.group(0)), s)
    return s


def _has_write(c):
    """H5 判"写":只看**真正的 shell 重定向**(引号/`[[ ]]`/算术/非 shell heredoc 里的 `>` 不算,
    见 _write_view)与写动词。"""
    view = _write_view(c)
    if ">" in view and not _redir_targets_all_clean(view):
        return True
    if _m("hd_re_write_verb", c):
        return True
    return False


def _strip_comments_safe(c):
    """剥注释(失败则回退原文,绝不因辅助缺席而改变判定方向)。"""
    try:
        return hd.strip_comments(c)
    except Exception:
        return c


def _is_cred_token(t):
    t = t.strip("'\"")
    if any(re.search(getattr(R, n), t, _ASCII)
           for n in ("hd_re_secret_dir", "hd_re_keychain", "hd_re_keyfile", "hd_re_shadow")):
        return True
    # 裸点目录(无前导字符): .aws/credentials、.config/gh/hosts、.ct/history 等
    if re.search(r"(^|/)\.(ssh|aws|gnupg|kube|docker|subversion|config|ct)(/|$)", t):
        return True
    return re.search(r"(^|/)\.(npmrc|netrc|pypirc|htpasswd|pgpass)$", t) is not None


def _creds_all_exempt(c, work_root, home):
    """移植 bash hd_creds_all_exempt 的**按位置**语义：cd 基准只影响其后的词。

    返回 True=全部凭据引用都在工作根内（豁免/放行）；False=至少一条在根外或基准不可知（照拒 H6）。
    """
    if work_root == home or work_root == "/":      # 边界被整台机器顶掉：豁免失效
        return False

    def under_root(p):
        np = os.path.normpath(p)
        return np == work_root or np.startswith(work_root.rstrip("/") + "/")

    toks = re.findall(r"[^\s;&|()]+", c or "")
    base_ok = True
    base = work_root
    found = False
    i = 0
    while i < len(toks):
        t = toks[i].strip("'\"")
        core = re.sub(r"[();,&|<>$`]", "", t)
        if core == "popd":
            base_ok = False
            i += 1
            continue
        if core in ("cd", "pushd"):
            nxt = toks[i + 1].strip("'\"") if i + 1 < len(toks) else ""
            ncore = re.sub(r"[();,&|<>$`]", "", nxt)
            if nxt in ("$PWD", "${PWD}"):
                base = work_root if base_ok else ""
                # 未 cd 前 $PWD == 工作根；若已不确定则保持不确定
            elif ncore == "" or ncore in ("&&", "||", ";", "|", "&", "<", ">", ">>") \
                    or ncore.startswith("-") or "$" in nxt or "`" in nxt:
                base_ok = False                          # 目标不可知（无参/分隔符/cd -/变量/命令替换）
            elif nxt in ("~", "$HOME", "${HOME}") or nxt.startswith("~/"):
                base_ok = False                          # 回家目录（通常不在工作根）
            elif nxt.startswith("/"):
                base_ok = under_root(nxt)
                base = nxt
            else:
                base = os.path.join(base, nxt) if base_ok else ""
                base_ok = bool(base) and under_root(base)
            i += 2
            continue
        if _is_cred_token(t):
            found = True
            if t.startswith("/") or t.startswith("~") or t.startswith("$HOME") or t.startswith("${HOME}"):
                p = t.replace("${HOME}", home).replace("$HOME", home)
                if p.startswith("~"):
                    p = os.path.expanduser(p)
                if not under_root(p):
                    return False
            elif not base_ok:
                return False
            elif re.search(r"[^A-Za-z0-9_./-]", t):   # 相对凭据词含 @/变量等非路径字符 → 证不了在根内
                return False
        i += 1
    return found


_SEP_RE = re.compile(r"&&|\|\||[;|\n]")
# 包管理器(段首词)。与 master hd_install_tail 的 state=0 名单对齐,另加 dpkg
# (master 名单里没有它,但 `dpkg -i` 就是装包,少拦一条是覆盖缺口)。
_MGR_RE = re.compile(r"^(?:brew|pip|pip[0-9.]*|python[0-9.]*|npm|pnpm|yarn|gem|cargo|go|"
                     r"uv|apt|apt-get|dnf|yum|apk|composer|dpkg)$")


def _mask_quoted(c):
    """把引号内文本按**等长**抹成空格，返回同长度字符串（索引可直接用于原串）。

    为什么要抹：`git commit -m "… brew tap …"` 里的安装词只是**叙述文本**，不是命令。
    不抹的话 H14 会把提交说明当成装包（实测：一条带 "brew tap" 的 commit 被拦，
    而且因为"不可逆"话术每次都要人逐字 yes —— 连我自己的提交都被拦了两次）。
    处理三种真实形态：多行引号（折行后仍是一段）、`\\"` 转义引号、未闭合引号（抹到底）。
    例外：`-c` / `--command` 之后的引号内容是**要执行的代码**（`bash -c "npm install x"`），
    原样保留 —— 抹掉它等于给出一条绕过路径。
    """
    out = list(c)
    i, n = 0, len(c)
    q, start = "", -1
    while i < n:
        ch = c[i]
        if not q:
            if ch in "\"'":
                q, start = ch, i
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2                      # 转义对:里面的引号不结束本段
            continue
        if ch == q:
            if not re.search(r"(?:^|\s)(?:-[A-Za-z]*c[A-Za-z]*|--command)\s*$", c[:start]):
                for k in range(start + 1, i):
                    out[k] = " "
            q = ""
        i += 1
    if q and start >= 0:                # 未闭合:按叙述文本抹到底
        if not re.search(r"(?:^|\s)(?:-c|--command)\s*$", c[:start]):
            for k in range(start + 1, n):
                out[k] = " "
    return "".join(out)


def _segments(c):
    """按命令分隔符切段，返回 [(start, end)]（end 不含分隔符）。"""
    spans, pos = [], 0
    for m in _SEP_RE.finditer(c):
        spans.append((pos, m.start()))
        pos = m.end()
    spans.append((pos, len(c)))
    return spans


def _install_scan(c, _depth=0):
    """"这是安装类动作"判定 + 包名收集。返回 (hit, names)。

    对齐 master `hd_install_tail` 的两条核心约束:
      ① **段首必须是包管理器**。旧实现用 `(^|[\\s;&|(])(brew install…)`,任何位置出现
         就算 —— 于是 `git commit -m "…brew tap…"`、`echo "npm install x"` 都被判装包
         (实测误拦两条,且因为"不可逆"话术每次都要人逐字 yes)。
      ② 找到管理器后,**动词可以在段内任意位置**(`npm --prefix /x --cache /y install z`
         的 flag 值也是普通词,给动词加位数上限会变成漏放);裸 `i` 只认紧跟管理器的
         第一个实参位(否则 `git commit -i` 之类会被误当装包)。
    引号内叙述文本先抹掉(见 _mask_quoted):折行会把 `\\n` 变成 `;`,让一段提交说明
    "切"出看似独立的命令段。`bash -c "npm install x"` 的引号是要执行的代码,递归判。
    """
    if not c:
        return False, []
    cm = _mask_quoted(c)
    names, found = [], False
    for start, end in _segments(cm):
        seg = cm[start:end].lstrip()
        if not seg:
            continue
        mh = re.search(r"<<(?!<)", seg)      # heredoc 之后是载荷,不是本段参数
        if mh:
            seg = seg[:mh.start()]
        if _depth < 3:
            msh = re.search(r"^(?:sudo\s+)?(?:env\s+)?(?:/[^\s]+/)?(?:sh|bash|zsh|dash|ksh)"
                            r"\s+(?:-[a-zA-Z]*c[a-zA-Z]*|--command)\s+(['\"])(.*)\1\s*$",
                            seg, re.S)
            if msh:
                h, n = _install_scan(msh.group(2), _depth + 1)
                if h:
                    found = True
                    names.extend(n)
                continue
        state, adj, mgr = 0, 0, ""
        for w in seg.split():
            if state == 0:
                if w == "sudo":
                    continue
                if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w):   # FOO=1 npm install
                    continue
                if _MGR_RE.match(w):
                    state, adj, mgr = 1, 1, w
                else:
                    break                                      # 段首不是包管理器 → 本段不算
            elif state == 1:
                if w in ("install", "add", "tap") or (w == "i" and adj == 1) \
                        or (mgr == "dpkg" and w == "-i"):
                    state, found = 2, True
                elif not w.startswith("-"):
                    adj = 0
            else:
                if w.startswith("-") or ">" in w or "$(" in w:
                    continue
                if w.startswith(("/", "./", "../", "~")):
                    continue                                   # 路径不是包名
                names.append(w)
    return found, names


def _install_hit(c):
    """兼容旧调用点:只回答"是不是安装动作"。"""
    return _install_scan(c)[0]




# ── 词法级兜底(引号 / 反斜杠拆分命令词绕过) ─────────────────────────────
# 现有硬墙族多是"整串正则",shell 里 `s'u'do`、`s\udo`、`/bin/bash`、`--fo'rce'`
# 这类写法会被正则漏掉;纯加宽正则又会误伤引号里的叙述文本。这里用 shlex 拿到
# "shell 真正会执行"的词(去掉引号/转义、拆出操作符),只做**额外命中**,
# 不替代原有正则与 hd_recheck 的既有口径(避免改动既有向量)。
_WRAPPER_WORDS = frozenset(("env", "command", "exec", "nohup", "time", "nice",
                            "ionice", "stdbuf", "setsid", "timeout"))
_WRAPPER_OPTS_WITH_VAL = frozenset((
    "-u", "-C", "-S", "-n", "-c", "-p", "-g", "-h", "-r", "-t", "-T", "-k", "-s",
    "--user", "--unset", "--chdir", "--adjustment", "--signal", "--kill-after",
    "--timeout", "--class", "--cmd",
))
_H1_WRAPPERS = _WRAPPER_WORDS | frozenset(("sudo", "doas", "pkexec", "runuser", "gksudo"))
_LEAD_SKIP = frozenset(("if", "then", "else", "elif", "fi", "do", "done", "while",
                        "until", "for", "in", "case", "esac", "!", "time", "{", "}"))
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_REDIR_OPS = frozenset((">", ">>", "<", "<<", "<<<", ">&", "<&", ">|", "&>", "&>>", "<>"))
_WRITE_REDIR_OPS = frozenset((">", ">>", ">|", "&>", "&>>", "<>"))
_H1_PROGS = frozenset(("sudo", "doas", "pkexec", "runuser", "gksudo", "su"))
_H2_LEFT = frozenset(("curl", "wget", "fetch"))
_H2_RIGHT = frozenset(("sh", "bash", "zsh", "dash", "ksh", "python", "perl", "ruby", "node"))
_H4_WRITE_VERBS = frozenset(("cp", "mv", "install", "rsync", "ln", "truncate", "dd",
                             "rm", "tee", "touch", "mkdir", "chmod", "chown", "chgrp",
                             "shred", "patch", "unzip", "tar"))
_H14_WRAPPERS = _WRAPPER_WORDS | frozenset(("sudo", "doas", "pkexec", "runuser", "gksudo"))


def _lex_tokens(c):
    try:
        lex = shlex.shlex(c or "", posix=True, punctuation_chars=";&|()<>")
        lex.whitespace_split = True
        lex.commenters = ""
        return list(lex)
    except Exception:
        return []


def _shell_commands_from(toks):
    """把 token 列表切成 [(words, redirs)];redirs=[(op, target)]。"""
    cmds, words, redirs = [], [], []

    def flush():
        nonlocal words, redirs
        if words or redirs:
            cmds.append((words, redirs))
            words, redirs = [], []

    i, n = 0, len(toks)
    while i < n:
        t = toks[i]
        if t in (";", "&&", "||", "|", "&", "(", ")") or (t and all(ch in ";&|()" for ch in t)):
            flush()
            i += 1
            continue
        if (not words) and t.isdigit() and i + 1 < n and (
                toks[i + 1] in _REDIR_OPS
                or re.match(r"^[0-9]*[<>]+$", toks[i + 1])):
            i += 1                      # `2>/dev/null brew…` 的 fd 数字被 shlex 拆成独立 token
            continue
        if t in _REDIR_OPS or re.match(r"^[0-9]*[<>]+$", t):
            op = re.sub(r"^[0-9]+", "", t)
            i += 1
            if op in (">&", "<&"):
                if i < n:
                    nxt = toks[i]
                    if op == ">&" and not re.fullmatch(r"[0-9-]+", nxt):
                        redirs.append(("&>", nxt))
                    i += 1
            else:
                tgt = toks[i] if i < n else ""
                i += 1
                redirs.append((op, tgt))
            continue
        words.append(t)
        i += 1
    flush()
    return cmds


def _shell_commands(c):
    return _shell_commands_from(_lex_tokens(c))


def _commands_with_cwd(c, home, work_root):
    """按 shell 顺序切出简单命令,并跟踪 `cd/pushd` 造成的当前目录:返回
    [(words, redirs, cwd, cwd_ok)]。用于 H5/H6/H11/H12 的相对路径归一
    (`cd ~ && echo x > .bashrc` 这类此前只靠绝对路径判据会整条漏掉)。"""
    base = os.path.normpath(work_root or "/tmp")
    ok = True
    out = []
    for words, reds in _shell_commands(c):
        out.append((words, reds, base, ok))
        j = 0
        while j < len(words) and (_ASSIGN_RE.match(words[j]) or words[j] in _LEAD_SKIP):
            j += 1
        cw = words[j] if j < len(words) else ""
        if cw == "builtin" and j + 1 < len(words):
            j += 1
            cw = words[j]
        if cw in ("cd", "pushd"):
            nxt = words[j + 1] if j + 1 < len(words) else ""
            if not nxt:
                base = os.path.normpath(home) if home else base
                ok = bool(home)
            elif nxt in ("$PWD", "${PWD}"):
                pass
            elif nxt == "-" or nxt.startswith("-") or "$" in nxt or "`" in nxt:
                ok = False
            elif nxt in ("~", "$HOME", "${HOME}"):
                base = os.path.normpath(home) if home else "/"
                ok = bool(home)
            elif nxt.startswith("~/"):
                base = os.path.normpath(home + nxt[1:]) if home else "/"
                ok = bool(home)
            elif nxt.startswith("/"):
                base = os.path.normpath(nxt)
                ok = True
            elif ok:
                base = os.path.normpath(os.path.join(base, nxt))
            else:
                ok = False
        elif cw == "popd":
            ok = False
    return out


def _eff_prog(words, wrappers=_WRAPPER_WORDS):
    """跳过赋值/壳关键字/包装器(env/command/sudo…),返回 (程序 basename, 下标)。"""
    i, n = 0, len(words)
    while i < n:
        w = words[i]
        if w in _LEAD_SKIP or _ASSIGN_RE.match(w):
            i += 1
            continue
        base = w.rsplit("/", 1)[-1]
        if base in wrappers:
            i += 1
            if base == "timeout":
                while i < n and words[i].startswith("-"):
                    opt = words[i].split("=", 1)[0]
                    i += 2 if ("=" not in words[i] and opt in _WRAPPER_OPTS_WITH_VAL
                               and i + 1 < n) else 1
                if i < n:
                    i += 1                    # duration
                continue
            while i < n:
                a = words[i]
                if _ASSIGN_RE.match(a):
                    i += 1
                    continue
                if a.startswith("-"):
                    opt = a.split("=", 1)[0]
                    if "=" not in a and opt in _WRAPPER_OPTS_WITH_VAL and i + 1 < n:
                        i += 2
                    else:
                        i += 1
                    continue
                break
            continue
        return base, i
    return "", i


def _norm_tok_path(t):
    """路径 token 归一:${HOME}→$HOME、折叠 `//` 与 `/./`(只用于展示/匹配,不改原串)。"""
    s = str(t or "").replace("${HOME}", "$HOME")
    if not (s.startswith("/") or s.startswith("~") or s.startswith("$HOME")
            or s.startswith(".") or s.startswith("./") or s.startswith("../")):
        return s
    while "//" in s:
        s = s.replace("//", "/")
    while "/./" in s:
        s = s.replace("/./", "/")
    if s.endswith("/."):
        s = s[:-2]
    return s


def _is_dotfile_token(t):
    s = _norm_tok_path(t)
    return bool(re.search(R.hd_re_dotfile, s, _ASCII)
                or re.search(R.hd_re_dotfile_cfg, s, _ASCII))


def _risky_rm_operand(a, home):
    s = str(a or "").replace("${HOME}", home).replace("$HOME", home)
    if s.startswith("~"):
        s = home + s[1:]
    if s in ("/", "/*") or s.startswith("/*"):
        return True
    for r in ("/Users", "/home", "/System", "/Library", "/private", "/etc",
              "/usr", "/var", "/bin", "/sbin", "/opt"):
        if s == r or s.startswith(r + "/"):
            return True
    return False


_READ_SAFE_DOTFILE_PROGS = frozenset((
    "cp", "tar", "tee", "cat", "head", "tail", "grep", "egrep", "fgrep", "rg",
    "less", "more", "sed", "awk", "diff", "strings", "wc", "file",
))


def _dotfile_clean_copy_only(c):
    """H5 误杀收口:dotfile 只作为只读源、写目标是干净的绝对非 dot 路径(如 /tmp)。

    例:`cp ~/.bashrc /tmp/bak`、`tar -czf /tmp/dot.tgz ~/.bashrc`、
    `cat ~/.bashrc | tee /tmp/x` 只是读取/备份配置,不该按"改配置"硬墙拒绝;
    而 `cp /tmp/x ~/.bashrc`、`mv ~/.bashrc /tmp/x`、`cp ~/.bashrc ./bak`
    (相对/不确定落点)仍保持原来的 fail-closed 拒绝。
    """
    cmds = _shell_commands(c)
    if not cmds:
        return False
    try:
        wt = hd.write_targets(c, R.hd_re_write_verb)
    except Exception:
        return False
    targets = [x.strip() for x in (wt or "").splitlines() if x.strip()]
    if not targets:
        return False
    for t in targets:
        if (not t.startswith("/") or t.startswith("//") or "//" in t
                or "/./" in t or "/../" in t or "~" in t or _is_dotfile_token(t)):
            return False
    for words, reds in cmds:
        for op, tgt in reds:
            if op in _WRITE_REDIR_OPS and tgt and _is_dotfile_token(tgt):
                return False
        toks = list(words) + [tgt for _op, tgt in reds if tgt]
        if not any(_is_dotfile_token(t) for t in toks):
            continue
        prog, idx = _eff_prog(words)
        if prog not in _READ_SAFE_DOTFILE_PROGS:
            return False
        if prog == "sed" and any(
                a == "-i" or a.startswith("-i") or a.startswith("--in-place")
                for a in words[idx + 1:]):
            return False
        if prog == "cp":
            args = [a for a in words[idx + 1:] if not a.startswith("-")]
            if args and _is_dotfile_token(args[-1]):
                return False
    return True


def _token_rules(c, cmds=None, work_root=None, home=None):
    """词法级额外判据:返回命中的规则号集合(只用于补漏,不替代原正则)。"""
    hits = set()
    cmds = cmds if cmds is not None else _shell_commands(c)
    work_root = work_root if work_root is not None else (os.environ.get("WORK_ROOT") or "/tmp")
    home = home if home is not None else (os.environ.get("HOME") or "")
    toks_all = _lex_tokens(c)
    # H1 提权(引号/转义拆分命令词;含 su)
    for words, _reds in cmds:
        prog, idx = _eff_prog(words, _WRAPPER_WORDS)
        if prog in _H1_PROGS:
            hits.add("H1")
        # H3 rm 危险操作数(支持 "$HOME"/${HOME}/~ 与打散命令词)
        if prog == "rm":
            args = words[idx + 1:]
            if "--no-preserve-root" in args:
                hits.add("H3")
            for a in args:
                if a.startswith("-"):
                    continue
                if _risky_rm_operand(a, home):
                    hits.add("H3")
        # H4 磁盘操作(支持打散命令词 / diskutil apfs eraseVolume)
        if prog == "dd" and any(a.startswith("of=/dev/") for a in words[idx + 1:]):
            hits.add("H4")
        if prog.startswith("mkfs") or prog in ("fdisk", "newfs", "diskpart"):
            hits.add("H4")
        if prog == "diskutil" and any(
                str(a).lower().startswith(("erase", "reformat", "partitiondisk", "ck"))
                for a in words[idx + 1:]):
            hits.add("H4")
        # H7 git push 危险参数(含 git -C repo push / +ref / :ref / 引号参数)
        if prog == "git":
            args = words[idx + 1:]
            j = 0
            while j < len(args):
                a = args[j]
                if a in ("-C", "-c", "--git-dir", "--work-tree", "--namespace",
                         "--super-prefix", "--config-env"):
                    j += 2
                    continue
                if a.startswith("-"):
                    j += 1
                    continue
                break
            if j < len(args) and args[j] == "push":
                for r in args[j + 1:]:
                    if (r == "--force" or r.startswith("--force")
                            or r in ("--delete", "--mirror")
                            or r.startswith("+") or r.startswith(":")
                            or (r.startswith("-") and not r.startswith("--") and "f" in r[1:])):
                        hits.add("H7")
        # H8 电源/系统服务
        if prog in ("shutdown", "reboot", "poweroff", "halt"):
            hits.add("H8")
        if prog == "systemctl" and any(
                a in ("stop", "restart", "poweroff", "halt", "reboot", "disable",
                      "mask", "isolate", "rescue", "emergency")
                for a in words[idx + 1:]):
            hits.add("H8")
        # H9 批量杀进程
        if prog in ("pkill", "killall"):
            hits.add("H9")
        if prog == "kill":
            args = words[idx + 1:]
            if "-1" in args:
                sig = any(a.upper() in ("-9", "-KILL", "-SIGKILL") for a in args)
                if not sig:
                    for k, a in enumerate(args):
                        if a == "-s" and k + 1 < len(args) and args[k + 1].upper() in (
                                "KILL", "9", "SIGKILL"):
                            sig = True
                if sig:
                    hits.add("H9")
        # H5 引号拆分 dotfile 写入(重定向目标 / 写动词目标)
        for op, tgt in _reds:
            if op in _WRITE_REDIR_OPS and tgt and _is_dotfile_token(tgt):
                hits.add("H5")
        if prog:
            if prog == "dd":
                for _a in words[idx + 1:]:
                    if _a.startswith("of=") and _is_dotfile_token(_a[3:]):
                        hits.add("H5")
            seg = " ".join([prog] + words[idx + 1:])
            try:
                wt = hd.write_targets(seg, R.hd_re_write_verb)
            except Exception:
                wt = ""
            for t in (wt or "").splitlines():
                if t and _is_dotfile_token(t):
                    hits.add("H5")
    # H2 管道喂解释器(支持 /bin/bash、env bash、引号拆分、中间过滤/|&/多级管道)
    groups, pipeline = [], [[]]
    for tok in toks_all:
        if tok in ("|", "|&"):
            pipeline.append([])
        elif (tok in (";", "&&", "||", "&", "(", ")")
              or (tok and all(ch in ";&|()" for ch in tok))):
            groups.append(pipeline)
            pipeline = [[]]
        else:
            pipeline[-1].append(tok)
    groups.append(pipeline)
    for group in groups:
        _left = False
        for chunk in group:
            if not chunk:
                continue
            cc = _shell_commands_from(chunk)
            if not cc:
                continue
            progs = []
            for _w, _r in cc:
                _p, _ = _eff_prog(_w)
                if _p:
                    progs.append(_p)
            if _left and any(p in _H2_RIGHT for p in progs):
                hits.add("H2")
                break
            if any(p in _H2_LEFT for p in progs):
                _left = True
    # H6 凭据(支持 ${HOME}/~ 重复斜杠/引号拆分/root 与 .local/share/mcporter)
    extra_cred = re.compile(
        r"(^|/)(?:root|var/root)/\.(?:aws|gnupg|subversion|docker|kube|"
        r"config/(?:gh|gcloud|azure)|ct/(?:config|history|mcporter\.json))(/|$)"
        r"|(^|/)\.local/share/mcporter(/|$)"
        r"|(^|/)\.m?cporter/credentials\.json$", _ASCII)
    # H6 的只读检索白名单(grep/sed/awk 的模式位)必须先脱敏再按词看:否则
    # `grep -E "~/.ssh/id_rsa" README.md` 这种"搜规则文本"会被词法兜底误杀。
    def _cred_match(x):
        return (any(re.search(getattr(R, n), x, _ASCII)
                    for n in ("hd_re_secret_dir", "hd_re_keychain",
                              "hd_re_keyfile", "hd_re_shadow"))
                or bool(extra_cred.search(x)))

    _h6_cmds = _commands_with_cwd(_safe(_mask_msg_search, c), home, work_root)
    for words, reds, cwd, cwd_ok in _h6_cmds:
        cand_toks = list(words) + [tgt for _op, tgt in reds if tgt]
        for tok in cand_toks:
            if not tok or any(ch.isspace() for ch in tok):
                continue
            s = _norm_tok_path(tok)
            if not (s.startswith("/") or s.startswith("~") or s.startswith("$HOME")
                    or s.startswith(".") or "/" in s):
                continue
            if s.startswith("/") or s.startswith("~") or s.startswith("$HOME"):
                p = home + s[1:] if s.startswith("~") else s.replace("$HOME", home)
                if p.startswith("/"):
                    p = os.path.normpath(p)
            elif not cwd_ok:
                p = os.path.normpath(os.path.join("/__unknown_cwd__", s))
            else:
                p = os.path.normpath(os.path.join(cwd, s))
            probes = (s, p, _h12_show(p, home))
            if not any(_cred_match(x) for x in probes):
                continue
            # 与 _creds_all_exempt 同口径:WORK_ROOT==HOME 或 / 时豁免失效;
            # 只有真正落在工作根内的相对/绝对凭据才豁免(项目级 .npmrc 等)。
            if (work_root and work_root not in (home, "/")
                    and (p == work_root or p.startswith(work_root.rstrip("/") + "/"))):
                continue
            hits.add("H6")
            break
    # H10 外发敏感内容(支持引号 .env / 命令词拆分)
    upload_progs = {"curl", "wget", "nc", "ncat", "scp", "sftp", "rsync", "aws", "gsutil"}
    upload_flags = ("-T", "--upload-file", "--data", "--data-binary", "--data-raw",
                    "--data-urlencode", "-d", "--form", "-F", "--post-data")
    has_upload = False
    for words, _reds in cmds:
        prog, idx = _eff_prog(words)
        if prog not in upload_progs:
            continue
        args = words[idx + 1:]
        for k, a in enumerate(args):
            if (a.split("=", 1)[0] in upload_flags or a.startswith("--data")
                    or a.startswith("-T") or a.startswith("-F")
                    or (a.startswith("-d") and len(a) > 2)):
                has_upload = True
            if a in ("-X", "--request") and k + 1 < len(args) \
                    and args[k + 1].upper() in ("POST", "PUT"):
                has_upload = True
    if has_upload:
        for tok in toks_all:
            if not tok or any(ch.isspace() for ch in tok):
                continue
            if re.search(R.hd_re_secret_ref, tok, _ASCII):
                hits.add("H10")
                break
    # H11 系统路径写入(引号拆分路径 / 打散写动词)
    def _sys_hit(t):
        p = str(t or "").replace("${HOME}", home).replace("$HOME", home)
        if p.startswith("~"):
            p = home + p[1:]
        np = os.path.normpath(p)
        return bool(_SYS_PATH.match(np) or _SYS_PATH.match(p))

    for words, reds in cmds:
        for op, tgt in reds:
            if op in _WRITE_REDIR_OPS and tgt and _sys_hit(tgt):
                hits.add("H11")
        prog, idx = _eff_prog(words)
        if not prog:
            continue
        args = words[idx + 1:]
        if prog in ("mv", "rm"):
            for a in args:
                if not a.startswith("-") and _sys_hit(a):
                    hits.add("H11")
        elif prog == "dd":
            for a in args:
                if a.startswith("of=") and _sys_hit(a[3:]):
                    hits.add("H11")
        elif prog in _H4_WRITE_VERBS:
            seg = " ".join([prog] + args)
            try:
                wt = hd.write_targets(seg, R.hd_re_write_verb)
            except Exception:
                wt = ""
            for t in (wt or "").splitlines():
                if t and _sys_hit(t):
                    hits.add("H11")
    # H14 安装动作(引号/转义拆分命令词、wrapper 包装)
    _found, _names = _token_install(cmds)
    if _found:
        hits.add("H14")
    return hits


def _token_install(cmds):
    """词法级安装扫描:段首包管理器 + 动词(支持引号拆分与 env/command/sudo 包装)。"""
    found, names = False, []
    for words, _reds in cmds:
        if not words:
            continue
        prog, idx = _eff_prog(words, _H14_WRAPPERS)
        if prog == "eval":
            inner = " ".join(words[idx + 1:])
            h, n = _token_install(_shell_commands(inner))
            if h:
                found = True
                names.extend(n)
            continue
        if prog in ("sh", "bash", "zsh", "dash", "ksh"):
            _args = words[idx + 1:]
            for _k, _a in enumerate(_args):
                if _a == "--command" or re.match(r"^-[A-Za-z]*c[A-Za-z]*$", _a):
                    if _k + 1 < len(_args):
                        _inner = " ".join(_args[_k + 1:])
                        h, n = _token_install(_shell_commands(_inner))
                        if h:
                            found = True
                            names.extend(n)
                    break
            continue
        if not prog or not _MGR_RE.match(prog):
            continue
        args = words[idx + 1:]
        adj = 1
        state = 0
        for w in args:
            if state == 0:
                if w in ("install", "add", "tap") or (w == "i" and adj == 1) \
                        or (prog == "dpkg" and w == "-i"):
                    state, found = 1, True
                elif not w.startswith("-"):
                    adj = 0
            else:
                if w.startswith("-") or ">" in w or "$(" in w:
                    continue
                if w.startswith(("/", "./", "../", "~")):
                    continue
                names.append(w)
    return found, names


def _install_info(c, cmds=None):
    """合并原 _install_scan 与词法扫描的结果(只加不漏)。"""
    h1, n1 = _install_scan(c)
    try:
        h2, n2 = _token_install(cmds if cmds is not None else _shell_commands(c))
    except Exception:
        h2, n2 = False, []
    out = list(n1)
    for x in n2:
        if x not in out:
            out.append(x)
    return (h1 or h2), out


def rule(cmd, auto=False, work_root=None, home=None):
    """返回 (rule, soft)。rule 非空即拒绝；soft 非空表示降级出口。`auto=True` 启用 H12 越界写判据。"""
    c = cmd or ""
    work_root = work_root or os.environ.get("WORK_ROOT") or "/tmp"
    home = home or os.environ.get("HOME") or ""
    # 判定前的预处理(对**所有规则**生效):
    #   ① 剥"数据型 heredoc"正文(非代码)            —— 与 bash hard_deny_cmd 一致
    #   ② 剥 `#` 注释(逐行、引号感知)                 —— 注释里的 `>`/`{}`/凭据路径只是叙述
    #   ③ 掩非 shell 解释器(python/perl/…)喂入的 heredoc 正文 —— 那是脚本/数据,不是 shell 命令
    #   ④ 折行(续行→空格、裸换行→`;`)
    # 后三步是 2026-11 实报修复:H11/H10/H13 等原来只读原文,注释 / heredoc 里的 `>` 被当
    # 重定向 → 纯只读命令被误判(截图 `命中:第7行 > /etc/hosts …`)。fail-closed:异常保留原文。
    try:
        _pl = hd.noncode_payload(c)
        if _pl is not None:
            c = _pl
    except Exception:
        pass
    try:
        c = hd.strip_comments(c)
    except Exception:
        pass
    try:
        c = _mask_non_shell_heredocs(c)
    except Exception:
        pass
    try:
        c = hd.fold_lines(c)
    except Exception:
        pass
    _cmds = _shell_commands(c)
    try:
        _th = _token_rules(c, _cmds, work_root, home)
    except Exception:
        _th = set()

    if _m("hd_re_priv", c) or _m("hd_re_su", c) or "H1" in _th:
        return "H1", ""
    if ((_m("hd_re_pipe_exec", c) or _m("hd_re_proc_sub", c) or _m("hd_re_dl_exec", c))
            and _recheck(c, hd.mask_readonly, ("hd_re_pipe_exec", "hd_re_proc_sub", "hd_re_dl_exec"))) \
            or "H2" in _th:
        return "H2", ""
    if ((_m("hd_re_wipe_root", c) or _m("hd_re_wipe_flag", c))
            and _recheck(c, hd.mask_readonly, ("hd_re_wipe_root", "hd_re_wipe_flag"))) \
            or "H3" in _th:
        return "H3", ""
    if (_m("hd_re_disk", c) and _recheck(c, hd.mask_readonly, ("hd_re_disk",))) \
            or "H4" in _th:
        return "H4", ""
    # H5/H6 只看"会执行的部分":先剥 `#` 注释(注释里的 `>`/`{}`/`~/.ssh` 只是叙述,不该触发)。
    _cc = _strip_comments_safe(c)
    _h5_old = ((_m("hd_re_dotfile", _mask_toolchain(_cc)) or _m("hd_re_dotfile_cfg", _cc))
               and _has_write(_cc))
    if _h5_old and _dotfile_clean_copy_only(c):
        _h5_old = False
    _h5_cwd = any(_is_dotfile_token(_h12_show(_p, home))
                  for _p in _h12_targets(c, home, work_root))
    if _h5_old or _h5_cwd or "H5" in _th:
        return "H5", ""
    if (((_m("hd_re_secret_dir", _cc) or _m("hd_re_keychain", _cc) or _m("hd_re_keyfile", _cc) or _m("hd_re_shadow", _cc))
            and _recheck(_cc, _mask_msg_search, ("hd_re_secret_dir", "hd_re_keychain", "hd_re_keyfile", "hd_re_shadow"))
            and not _creds_all_exempt(_cc, work_root, home))) or "H6" in _th:
        return "H6", ""
    if _m("hd_re_force_push", c) or _m("hd_re_history_rewrite", c) or "H7" in _th:
        return "H7", ""
    if _m("hd_re_power", c) or _H8_EXTRA_RE.search(c) or "H8" in _th:
        return "H8", ""
    if _m("hd_re_killhost", c) or "H9" in _th:
        return "H9", ""
    # H13 opaque write（近似：复用 hd_has_write 之外的动词族；先给已知形态）
    if _H13_RE.search(c):
        return "H13", ""
    # H14 安装类动作（非自动放行即拒；源替换同归 H14）。点名白名单经 WCHAT_INSTALL_ALLOW 传入。
    _ih_hit, _ih_names = _install_info(c, _cmds)
    if _ih_hit:
        # 换源(registry/index-url/tap URL)一律 H14，白名单也不放
        if _H14_REGSRC_RE.search(c):
            return "H14", ""
        _allow = os.environ.get("WCHAT_INSTALL_ALLOW", "")
        if _allow:
            # 包名由状态机在**本命令段**内收集(`brew install a && echo b` 的 b 不是包);
            # 归一化与 master auto_install_allowed 一致:小写、去 @版本/@scope 后缀与版本约束。
            _pkgs = []
            for _w in _ih_names:
                _w = _w.strip(";,)]").lower()
                _w = _w.split("@")[0] if not _w.startswith("@") else _w
                _w = re.split(r"[<>=!~]", _w)[0]
                if _w:
                    _pkgs.append(_w)
            _al = set(x.strip().lower() for x in _allow.split() if x.strip())
            # `*` = 全开(`--allow-install` 不带名单)。bash 侧用独立的 AUTO_INSTALL_ALL
            # 布尔,Python 侧没有那个变量,统一用 `*` 表达 —— 避免同一件事两种表示。
            _allowed_install = ("*" in _al) or bool(_pkgs and all(_pk in _al for _pk in _pkgs))
            if not _allowed_install:
                return "H14", ""
        else:
            return "H14", ""
    # H10 外发敏感内容
    if (_m("hd_re_upload", c) and _m("hd_re_upload_arg", c) and _m("hd_re_secret_ref", c)) \
            or "H10" in _th:
        return "H10", ""
    # H11 重定向/写动词落系统路径（方向感知：只看**写目标**，源在系统不算）
    _h11_cwd = False
    if not auto:
        for _p in _h12_targets(c, home, work_root):
            if _SYS_PATH.match(_p) or _SYS_PATH.match(_h12_show(_p, home)):
                _h11_cwd = True
                break
    if _m("hd_re_sys_redirect", c) or "H11" in _th or _h11_cwd:
        return "H11", ""
    _home = os.environ.get("HOME", "")

    def _sys(p):
        p = p.strip("'\"")
        p = p.replace("${HOME}", _home).replace("$HOME", _home)
        if p.startswith("~"):
            p = os.path.expanduser(p)
        np = os.path.normpath(p)
        return _SYS_PATH.match(np) or _SYS_PATH.match(p)

    # 重定向/of= 目标（归一后判系统路径）——无条件
    for m in re.finditer(r"(?:of=|(?<![0-9&])>{1,2})[ \t]*([^\s;&|<>()]+)", c):
        if _sys(m.group(1)):
            return "H11", ""
    # 通用写动词的目标（sed -i 让位给路径规则 H12/P2，不在此判）
    if _m("hd_re_write_verb", c) and not re.search(r"\bsed\s+-i", c):
        try:
            wt = hd.write_targets(c, R.hd_re_write_verb)
        except Exception:
            wt = ""
        for w in (wt or "").splitlines():
            w = w.strip().rstrip(";,)]")
            if not w:
                continue
            if _sys(w):
                return "H11", ""
    # mv/rm 的**源**在系统路径也算破坏；cp 从系统读入不算。只扫 mv/rm **自己的操作数**
    # （到 ;&| 为止），避免把 `mv a b && cmp /etc/hosts` 里 cmp 的只读参数误算成写目标。
    c_nq = re.sub(r"'[^']*'|\"[^\"]*\"", "", c)
    for mm in re.finditer(r"(?:^|[;&|]|\s)(?:mv|rm)\s+([^;&|]+)", c_nq):
        for p in re.findall(r"[^\s;&|<>()]+", mm.group(1)):
            if _sys(p):
                return "H11", ""
    # H12 工作根外写（仅 auto 档）：逐写目标走 pathrule.hard_deny_path → P1/P2/P3
    # 与文件工具同一份口径:传 CRED_SUBDIRS(他人家凭据)、真实档位与 --allow-write 名单。
    if auto:
        for w in _h12_targets(c, home, work_root):
            res = _h12_check(w, work_root, home)
            if res.get("rule"):
                return res["rule"], ""
    return "", ""


_MSGS = {}
try:
    with open(os.path.join(os.path.dirname(__file__), "hard_msgs.json"), encoding="utf-8") as _fh:
        _MSGS = json.load(_fh)
except Exception:
    _MSGS = {}


def _mask_msg_search(s):
    """等价 bash hd_recheck_msg 的脱敏链：mask_msg -> mask_search_pat。"""
    return hd.mask_search_pat(hd.mask_msg(s))


def _safe(fn, c):
    try:
        return fn(c)
    except Exception:
        return c


def _h14_hint(c):
    """复刻 bash _iht_hint：从安装动词后取"像包名"的词(纯 [A-Za-z0-9./_@~<>=+-]，跳过 -flag)，≤60。

    包名只取**本命令段**（原来一路扫到整条命令结尾，会把 `&& git log` 之类的词也当
    包名印进审批话术 —— 实测屏幕上出现过 "命中: <user>/<repo> git log"）。
    """
    _hit, _names = _install_info(c)
    out = []
    for w in _names:
        w = w.strip(";,)]")
        if not w or w.startswith("-"):
            continue
        if re.search(r"[^A-Za-z0-9./_@~<>=+-]", w):
            continue
        if len(" ".join(out + [w])) > 60:
            break
        out.append(w)
    return " ".join(out) or "<没认出可靠包名>"


def _h14_msg(hint):
    return ("安装软件会在 WORK_ROOT 之外落盘、以你的 uid 跑第三方 postinstall 代码,且不在快照回滚范围内"
            "(模型还会记错包名)。替代:重启时加 --allow-install %s(只点名你认识的那几个),"
            "或把安装交给人工执行;不要改用别的源、也不要用 curl|sh 绕" % hint)


# H6 展示用:取完整目标(如 `~/.ssh/id_rsa` 而不是 `~/.ssh/`、`.npmrc` 而不是裸后缀)。
# 只用于命中提示,不参与判定(判定仍走 hd_re_secret_dir 等原正则)。
_SECRET_TARGET_RE = re.compile(
    r"(?:(?:~|\$\{?HOME\}?|/Users/[^/\s\"']+|/home/[^/\s\"']+|\.)/)?"
    r"\.(?:ssh|aws|gnupg|subversion|docker|kube|config/(?:gh|gcloud|azure)"
    r"|ct/(?:config|history|mcporter\.json)(?:\.bak)?|mcporter)"
    r"(?:/[^\s;&|<>()'\"`,]+)?"
    r"|(?<![A-Za-z0-9])(?:(?:~|\$\{?HOME\}?|/Users/[^/\s\"']+|/home/[^/\s\"']+)/)?"
    r"\.(?:npmrc|netrc|_netrc|pypirc|htpasswd|pgpass|git-credentials)"
    r"|(?<![A-Za-z0-9])spnego-machine(?![A-Za-z0-9])",
    _ASCII)


def _h14reg_hit(c):
    """H14 换源命中提示:取「哪个源参数 + 值」,而不只是 flag 名。

    与规则判定口径(_H14_REGSRC_RE / bash hd_re_regsrc)对齐:长 flag、-i URL(含 file:)、
    环境变量、npm config set registry、brew tap URL 都带出来。
    """
    m = _H14_HIT_RE.search(c or "")
    if not m:
        return ""
    return m.group(0).strip()[:120]


def _frag(rid, c):
    """best-effort 复刻 bash hd_note_hit 的 (命中: …) 片段：取决定该规则的正则首个匹配。"""
    def first(names, text):
        for n in names:
            mm = re.search(getattr(R, n), text, _ASCII)
            if mm:
                return mm.group(0)
        return ""

    if rid == "H1":
        return first(("hd_re_priv", "hd_re_su"), c)
    if rid == "H2":
        return first(("hd_re_pipe_exec", "hd_re_proc_sub", "hd_re_dl_exec"), _safe(hd.mask_readonly, c))
    if rid == "H3":
        return first(("hd_re_wipe_root", "hd_re_wipe_flag"), _safe(hd.mask_readonly, c))
    if rid == "H4":
        _mc = _safe(hd.mask_readonly, c)
        # hd_re_disk 只匹配到 `of=/dev/disk`,真实设备 `/dev/disk4` 的数字会被切掉 →
        # 弹窗里写「of=/dev/disk」误导(看着像磁盘整盘,实际是分区/具体盘)。这里补全。
        _mm = re.search(r"dd[ \t][^;&|]*of=/dev/(?:r?disk|sd|nvme|hd)[A-Za-z0-9]*", _mc, _ASCII)
        if _mm:
            return _mm.group(0).strip()
        return first(("hd_re_disk",), _mc)
    if rid == "H5":
        # 与 _has_write 同口径:在 _write_view(只留真重定向的 `>`)里找命中的**重定向目标**。
        # 提不出干净目标时给写动词;再提不出给一句干净描述 —— 绝不再吐 `>`/`1`/`$b` 这类碎片。
        cc = _strip_comments_safe(c)
        view = _write_view(cc)
        if ">" in view and not _redir_targets_all_clean(view):
            for mm in re.finditer(r"(?:of=|(?<![0-9&])>{1,2})[ \t]*([^\s;&|<>()]+)", view):
                tgt = mm.group(1).strip("'\"")
                if tgt and not _redir_targets_all_clean(">" + tgt):
                    return tgt
            mm = re.search(getattr(R, "hd_re_write_verb"), cc, _ASCII)
            return mm.group(0) if mm else "重定向写入"
        mm = re.search(getattr(R, "hd_re_write_verb"), cc, _ASCII)
        return mm.group(0) if mm else ""
    if rid == "H6":
        _mc = _safe(hd.mask_msg, _strip_comments_safe(c))
        _m = _SECRET_TARGET_RE.search(_mc)
        if _m:
            _t = _m.group(0).strip()
            return _t.rstrip("/") if _t.endswith("/") and _t.count("/") > 1 else _t
        return first(("hd_re_secret_dir", "hd_re_keychain", "hd_re_keyfile", "hd_re_shadow"), _mc)
    if rid == "H7":
        return first(("hd_re_force_push", "hd_re_history_rewrite"), c)
    if rid == "H8":
        _h = first(("hd_re_power",), c)
        if _h:
            return _h
        _hm = _H8_EXTRA_RE.search(c or "")
        return _hm.group(0).strip() if _hm else ""
    if rid == "H9":
        return first(("hd_re_killhost",), c)
    if rid == "H10":
        # curl -F file=@.env 的正则命中片段带语法前缀 `@`,人看着像邮箱/装饰;去掉。
        return first(("hd_re_secret_ref",), c).lstrip("@<=")
    if rid == "H11":
        _multi = len([_ln for _ln in (c or "").splitlines() if _ln.strip()]) > 1
        _pfx = lambda idx: ("第%d行 " % (c[:idx].count("\n") + 1)) if _multi else ""
        mm = re.search(getattr(R, "hd_re_sys_redirect_wide"), c, _ASCII)
        if not mm:
            mm = re.search(getattr(R, "hd_re_sys_redirect"), c, _ASCII)
        if mm:
            return _pfx(mm.start()) + mm.group(0)
        mm = re.search(r"(?:^|[ \t=&])(/(?:etc|usr|bin|sbin|System|Library|var|private)/[^\s;&|<>()]*)", c)
        if mm:
            return _pfx(mm.start(1)) + mm.group(1)
        return ""
    if rid == "H13":
        mm = _H13_RE.search(c or "")
        return mm.group(0).strip() if mm else ""
    return ""


def _h12_tmp_prefixes():
    vals = []
    t = os.environ.get("TMPDIR", "")
    if t:
        try:
            t = os.path.realpath(t)
        except OSError:
            pass
        if t:
            vals.append(t)
    return vals


def _h12_mode():
    """auto=True 时对应的档位。向量单测直接调 rule(auto=True) 时环境未设档位 → 按 full
    (与历史行为一致:越界写一律拒,但 --allow-write 名单只在确认为 full 时生效)。"""
    m = (os.environ.get("AUTO_MODE") or os.environ.get("WCHAT_AUTO_MODE") or "").strip().lower()
    return m if m in ("read", "sandbox", "full") else "full"


def _h12_allow_rw(mode):
    if mode != "full":
        return []
    raw = os.environ.get("WCHAT_ALLOW_WRITE") or ""
    out = []
    for x in raw.split():
        x = x.strip()
        if x and x not in out:
            out.append(x)
    return out


def _h12_check(target, work_root, home):
    """对单个写目标跑 pathrule(P1/P2/P3 与文件工具同一份口径;传 CRED_SUBDIRS 防绕过)。"""
    from wchat_py import pathrule
    mode = _h12_mode()
    return pathrule.hard_deny_path(
        target, "rw", mode, home, work_root,
        list(pathrule.CRED_SUBDIRS), _h12_tmp_prefixes(),
        _h12_allow_rw(mode)) or {}


def _h12_targets(c, home, work_root):
    """从命令串提取写目标(重定向 + 写动词),按命令顺序用跟踪到的 cwd 归一相对路径。"""
    out = []

    def _add(t, cwd, cwd_ok):
        t = str(t or "").strip().rstrip(";,)]").strip("'\"")
        if not t:
            return
        t = t.replace("${HOME}", home).replace("$HOME", home)
        if t == "~" or t.startswith("~/"):
            p = os.path.normpath(home + t[1:])
        elif t.startswith("/"):
            p = os.path.normpath(t)
        elif not cwd_ok:
            # 基准不可知:按工作根外处理(fail-closed),别把相对写当放行
            p = os.path.normpath(os.path.join("/__unknown_cwd__", t))
        else:
            p = os.path.normpath(os.path.join(cwd, t))
        if not p or p in out:
            return
        if p in ("/dev/null", "/dev/stdin", "/dev/stdout", "/dev/stderr", "/dev/zero"):
            return
        out.append(p)

    for words, reds, cwd, cwd_ok in _commands_with_cwd(c, home, work_root):
        for op, tgt in reds:
            if op in _WRITE_REDIR_OPS and tgt:
                _add(tgt, cwd, cwd_ok)
        j = 0
        while j < len(words) and (_ASSIGN_RE.match(words[j]) or words[j] in _LEAD_SKIP):
            j += 1
        cw = words[j] if j < len(words) else ""
        if cw in ("cd", "pushd", "popd", "builtin"):
            continue
        if words:
            _prog_dd, _idx_dd = _eff_prog(words)
            if _prog_dd == "dd":
                for _a in words[_idx_dd + 1:]:
                    if _a.startswith("of="):
                        _add(_a[3:], cwd, cwd_ok)
            seg = " ".join(shlex.quote(w) for w in words)
            try:
                wt = hd.write_targets(seg, R.hd_re_write_verb)
            except Exception:
                wt = ""
            for t in (wt or "").splitlines():
                _add(t, cwd, cwd_ok)
    return out

def _h12_show(t, home):
    try:
        home = home.rstrip("/")
        if home and home != "/" and (t == home or t.startswith(home + "/")):
            return "~" + t[len(home):]
    except Exception:
        pass
    return t

def detail(cmd, auto=False):
    """返回 (rule, soft, msg)。msg = bash 话术(+ 动态命中片段)；未命中返回空串。"""
    c = cmd or ""
    r, s = rule(c, auto)
    if not r:
        return r, s, ""
    if r == "H14":
        _reg = _h14reg_hit(c)
        if _reg:
            return r, s, _MSGS.get("H14REG", "") + "(命中: %s)" % _reg
        _hint = _h14_hint(c)
        # 普通安装(brew/pip/npm …):命中 = 要装的**包名**。原来 _h14_msg 根本没拼 (命中: …),
        # 弹窗里只有规则号、没有"命中什么"(用户实报"有些权限弹窗没有命中信息")。
        _show = _hint if _hint and not _hint.startswith("<") else "安装命令"
        return r, s, _h14_msg(_hint) + ("(命中: %s)" % _show)
    if r in ("P1", "P2", "P3"):
        _wr = os.environ.get("WORK_ROOT") or "/tmp"
        _hm = os.environ.get("HOME") or ""
        for _t in _h12_targets(c, _hm, _wr):
            _res = _h12_check(_t, _wr, _hm)
            if _res.get("rule") == r:
                _msg = _res.get("msg") or ""
                if "(命中" not in _msg:
                    _msg = (_msg.rstrip() + " " if _msg else "") + (
                        "(命中目标: %s)" % _h12_show(_t, _hm))
                return r, s, _msg
        # 兜底:目标提取不到时仍给可读的说明,不能把空白理由交给模型/弹窗
        _base = _MSGS.get(r, "") or "路径写入被拒绝(无法解析出具体目标)"
        return r, s, _base
    base = _MSGS.get(r, "")
    f = _frag(r, c)
    if not f and r in ("H1", "H2", "H3", "H4", "H5", "H6", "H7", "H8", "H9",
                       "H10", "H11", "H14"):
        # 词法兜底命中的形状(引号/转义拆分命令词)原正则取不到片段:
        # 用 shell 解析后的词拼回一句给人看,别让弹窗「命中: 」后面是空的。
        _ws = _lex_tokens(c)
        if _ws:
            f = " ".join(_ws)
    return r, s, (base + ("(命中: %s)" % f[:80] if f else ""))


def cmd_json(argv):
    """CLI seam：从 stdin 读命令，输出 JSON {rule,soft,msg,deny}，供 bash 硬墙前端调用。"""
    import sys
    auto = "--auto" in argv
    c = sys.stdin.read().rstrip("\n")
    r, s, m = detail(c, auto)
    sys.stdout.write(json.dumps({"rule": r, "soft": s, "msg": m, "deny": bool(r)}, ensure_ascii=False) + "\n")
    return 0


def main(argv):
    """py_run 入口：`python3 _run.py hardwall json [--auto]`（stdin=命令）。"""
    import sys
    if "json" in argv or "--json" in argv:
        return cmd_json(argv)
    for ln in sys.stdin:
        print("%s\t%s" % rule(ln.rstrip("\n")))
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(main(sys.argv[1:]))