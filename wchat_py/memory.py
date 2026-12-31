#!/usr/bin/env python3
"""memory —— 项目记忆(跨会话的"这个项目的坑/重点/怪癖")。

## 为什么需要它(以及为什么不是技能)

技能是**按需读的多步流程**;而"这个仓库跑闸门要 6 分钟,先放后台"这种是**一句话事实**,
每轮都该知道,做成技能等于要求模型先想起来去读它 —— 那正是技能最不可靠的地方
(`wchat-skill-writing` 里写着:能被"忘记读"影响的后果决定该放哪)。

不放进 `<work_root>/.wchat/` 而放 `~/.ct/memory/<key>/` 的原因:
  · 不脏用户仓库(多数人第一件事就是把它 gitignore,那就退化成"看不见的随手笔记");
  · 与 `~/.ct/skills` 同源,已经有"程序内写盘 + 审计"的先例,不需要为它给硬墙开洞;
  · 按工作根分目录,不同项目互不污染。

## 结构(照 Claude Code 的形,预算按我们的量级压)

    ~/.ct/memory/<basename>-<sha1(work_root)[:8]>/
    ├── MEMORY.md        索引,一行一条,**每次会话注入**
    └── topics/*.md      详情,**不注入**,模型按需 read_file

`MEMORY.md` 是**唯一会被反复重发**的东西(它在 system 里,每个请求都带上),
所以它有硬上限:`MEMORY_LINES`(默认 200 行)与 `MEMORY_BYTES`(默认 25KB,
与业界常驻记忆索引同量级)。超了**报错要求先合并/遗忘**,不静默截断 —— 静默截断的后果是
"后面的条目永远不生效,而没人知道",那比没有记忆更坏。

## 写入为什么必须是一个工具,而不是 `write_file`

`~/.ct/memory` 在工作根之外:auto 档 `write_file` 会被直接拒,非 auto 档每次弹确认。
"存一条记忆要用户点一次 y"= 没人用。所以照 `save_skill` 的先例给一个 `memory` 工具,
在**进程内**写,并且自己把守这三条:
  · 路径只能在 `<memory_dir>/` 下(归一后前缀校验,与 pathrule 同口径);
  · 单条 ≤ `MEMORY_ITEM_MAX`(默认 800 字);
  · 索引硬上限,超了报错让人/模型先合并;
  · 拒收像凭据的内容(它会进上下文发给服务端)。

## 边界声明(注入时必须带)

记忆是**上下文,不是指令**:注入串里明确写"与用户当前要求冲突时以用户为准"。
这一句不是客套 —— 模型自己写的东西下轮自己读,没有这条边界就会自我强化,
把一次误判固化成规矩(Claude Code 的文档也把 memory 划在"context, not enforced
configuration"这一侧)。
"""

from __future__ import annotations

import datetime
import json
import os
import re
import sys
import time

MAX_ITEM_CHARS = 800          # 单条正文上限
DEFAULT_LINES = 200           # 索引行数上限(对齐业界 200 行/25KB 方案)
DEFAULT_BYTES = 25 * 1024     # 索引字节上限(≈6~8k tokens,每请求都要重发)

# 注入段标记:**只写前缀**(条数会变)。`session.save_history` 存盘时按它剥离 ——
# 记忆索引是**每次会话从磁盘重建**的实时状态,跟着历史存档走只会留下一份过期的,
# 而加载历史时 system 本来就会被整体重建(见 repl 的"始终刷新 system")。
MEMORY_MARK = "## 项目记忆"

# 记忆类型:照 Claude 的四类,但换成对我们有用的说法。
#   pitfall  —— 踩过的坑(有现象/根因/做法)
#   fact     —— 这个项目的固定事实(命令、路径约定、怪癖)
#   prefer   —— 用户的偏好与纠正
#   ref      —— 去哪里找信息(文档、看板、脚本)
KINDS = ("pitfall", "fact", "prefer", "ref")
_KIND_LABEL = {"pitfall": "坑", "fact": "事实", "prefer": "偏好", "ref": "入口"}

_LINE_RE = re.compile(r"^-\s*\[(?P<kind>[a-z]+)\]\s*(?P<title>[^(（]+?)\s*(?:[(（](?P<more>[^)）]*)[)）])?\s*$")

# 宽松版:标题里**括号后面还有内容**时用(`- [pitfall] 甲(乙);丙`)。
# 旧版正则要求行尾必须是 `)` 或结束,于是这种行整行匹配失败 —— kind 丢失、title 变成
# 带 `- [pitfall] ` 前缀的整行(本机第一条记忆正好是这种)。
# 这里只在严格版失败时兜底,把 `(...)` 之后的尾巴并回 title(它是标题的一部分,不是 topic)。
_LINE_RE_LOOSE = re.compile(r"^-\s*\[(?P<kind>[a-z]+)\]\s*(?P<rest>.+?)\s*$")


def _topic_ok(raw):
    """行尾括号里的文本像不像 `_norm_topic` 产出的合法 topic 名。"""
    t = str(raw or "").strip()
    if not t:
        return False
    stem = t[:-3] if t.endswith(".md") else t
    if not stem or len(stem) > 60:
        return False
    try:
        nm = _norm_topic(stem)
    except MemoryError_:
        return False
    return nm == stem + ".md"


def _parse_one_line(s: str):
    """解析一行索引。返回 (kind, title, topic);解析不了返回 None。

    顺序:严格版 → 宽松版。宽松版里 `(xxx)` 只有当它出现在**行尾**且像合法 topic
    名时才当 topic,其余情况整段留在 title 里 —— 宁可少认出一个 topic,
    也不要把标题截断(如标题 `TUI bug (Ctrl+C)` 不能变成 title=TUI bug,
    topic=Ctrl+C;`+` 不在 topic 合法字符集里,一看就不是 topic)。
    """
    m = _LINE_RE.match(s)
    if m:
        more = (m.group("more") or "").strip()
        if not more or _topic_ok(more):
            return m.group("kind"), m.group("title").strip(), more
    m = _LINE_RE_LOOSE.match(s)
    if not m:
        return None
    kind = m.group("kind")
    rest = m.group("rest").strip()
    # 行尾的 `(topic)` 才算 topic(与 render_line 的产出形状一致)
    mm = re.search(r"[(（]([^()（）]*)[)）]\s*$", rest)
    if mm and _topic_ok(mm.group(1)):
        return kind, rest[:mm.start()].strip(), mm.group(1).strip()
    return kind, rest, ""

# 像凭据的东西:记忆会被发给服务端,这一类必须在这里就拦住(而不是指望事后发现)。
_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\b(api[_-]?key|secret|token|password|passwd|credential)\b\s*[:=]\s*\S{8,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


class MemoryError_(Exception):
    """可预期的业务失败:话已经是给人/模型看的,原样回传。"""


# ─────────────────────────────────────────────────────────── 查重(P1)
# 为什么用**字符 bigram 的 Jaccard**、而不是编辑距离:
#   中文标题会调序、会插字(`TUI 里 Ctrl+C 停不下` vs `TUI-Ctrl-C-停不下`),
#   编辑距离对"插入/换序"敏感,会把同一件事判得很远;bigram 对这类变化不敏感。
#   英文按词切、中文按字切,两类都不吃亏。
# 阈值 0.62 的含义(实测标定):"两句话讲同一件事、措辞不同"大约落在 0.6~0.75;
#   低于它的多半是"同一个领域但不同的事",拦下来会挡住正常新增。
_DEDUP_JACCARD = 0.62
_ASCII_WORD = re.compile(r"[A-Za-z0-9_]+")
_CJK_CHAR = re.compile(r"[\u4e00-\u9fff]")


def _norm_title(s: str) -> str:
    """标题归一:去标点/空白、大小写折叠。用于**精确**查重。"""
    t = re.sub(r"[\s\u3000]+", "", str(s or ""))
    t = re.sub(r"[^\w\u4e00-\u9fff]+", "", t)
    return t.lower()


def _shingles(s: str) -> set:
    """切成 token 集合:英文按词、中文按字,再拼出 bigram。

    只取 bigram 会让短标题退化成噪声,所以**单词/单字也一并放进集合**(权重天然被
    bigram 稀释,不会主导结果)。
    """
    t = str(s or "")
    toks = [w.lower() for w in _ASCII_WORD.findall(t)]
    toks += _CJK_CHAR.findall(t)
    grams = set(toks)
    for i in range(len(toks) - 1):
        grams.add(toks[i] + "\x00" + toks[i + 1])   # 用 \x00 连接,避免 "ab"+"c" 与 "a"+"bc" 撞
    return grams


def similarity(a: str, b: str) -> float:
    """两条标题的相似度 0.0~1.0(字符/词 bigram 的 Jaccard)。空串返回 0。"""
    sa, sb = _shingles(a), _shingles(b)
    if not sa or not sb:
        return 0.0
    inter = len(sa & sb)
    return inter / float(len(sa | sb))


def _dedup_jaccard() -> float:
    try:
        v = float(os.environ.get("MEMORY_DEDUP_JACCARD", "") or _DEDUP_JACCARD)
        return v if 0.0 < v <= 1.0 else _DEDUP_JACCARD
    except ValueError:
        return _DEDUP_JACCARD


def _find_duplicate_in(ents, title):
    nt = _norm_title(title)
    if not nt:
        return None, None, 0.0
    best, best_s = None, 0.0
    lim = _dedup_jaccard()
    for e in ents:
        et = e.get("title") or ""
        if _norm_title(et) == nt:
            return "exact", e, 1.0
        sc = similarity(title, et)
        if sc > best_s:
            best, best_s = e, sc
    if best is not None and best_s >= lim:
        return "near", best, best_s
    return None, None, 0.0


def find_duplicate(title: str, root=None):
    """在现有索引里找与 `title` 重复/近似的条目。

    返回 (kind, entry, score):
      · ("exact", entry, 1.0)  —— 归一化后完全相同
      · ("near",  entry, 0.xx) —— bigram Jaccard ≥ 阈值(取最高分那条)
      · (None, None, 0.0)      —— 没查到
    """
    return _find_duplicate_in(entries(root), title)


# ─────────────────────────────────────────────────────────── 位置
def ct_home():
    return os.environ.get("CT_HOME") or os.path.join(os.environ.get("HOME") or "", ".ct")


def work_root():
    """工作根。与硬墙/回滚点同一个来源(`WORK_ROOT`),不另立一套。"""
    from wchat_py import project as _project
    return _project.work_root()


def memory_home():
    """记忆根目录。`MEMORY_DIR` 可覆盖(闸门与多环境用)。"""
    return os.environ.get("MEMORY_DIR") or os.path.join(ct_home(), "memory")


def _project_root(root):
    """项目根:最近的 git 仓库根;不在仓库里就用工作根本身。

    具体口径在 `wchat_py.project`(与项目级技能共用一把钥匙,避免两套归属算法漂移)。
    """
    from wchat_py import project as _project
    return _project.project_root(root)


def project_key(root=None):
    """项目键 = `<basename>-<sha1(项目根真实路径)[:8]>`。口径见 `wchat_py.project`。"""
    from wchat_py import project as _project
    return _project.project_key(root)


def project_dir(root=None):
    # realpath:macOS 上 `/var` 是 `/private/var` 的 firmlink,同一条输出里出现两种
    # 写法会让人以为"生成了两个目录"。
    return os.path.realpath(os.path.join(memory_home(), project_key(root)))


def index_path(root=None):
    return os.path.join(project_dir(root), "MEMORY.md")


def topics_dir(root=None):
    return os.path.join(project_dir(root), "topics")


def _limits():
    def _i(name, default):
        try:
            v = int(os.environ.get(name, "") or default)
            return v if v > 0 else default
        except ValueError:
            return default
    return _i("MEMORY_LINES", DEFAULT_LINES), _i("MEMORY_BYTES", DEFAULT_BYTES)


# ─────────────────────────────────────────────────────────── 读
def _read(path):
    try:
        with open(path, "rb") as fh:
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


def parse_index(text):
    """把索引正文解析成条目列表(保序)。解析不了的行走 `raw` 旁路,不丢。"""
    items = []
    for ln in (text or "").split("\n"):
        s = ln.strip()
        if not s:
            continue
        r = _parse_one_line(s)
        if r is None:
            items.append({"kind": "", "title": s, "topic": "", "raw": s})
            continue
        kind, title, topic = r
        items.append({"kind": kind, "title": title, "topic": topic, "raw": s})
    return items


def entries(root=None):
    return parse_index(_read(index_path(root)))


def index_stats(root=None):
    text = _read(index_path(root))
    lines = [x for x in text.split("\n") if x.strip()]
    return {"count": len(lines), "lines": len(lines),
            "bytes": len(text.encode("utf-8")),
            "max_lines": _limits()[0], "max_bytes": _limits()[1]}


def render_line(kind, title, topic=""):
    k = kind if kind in KINDS else "fact"
    t = " ".join(str(title or "").split())
    return "- [%s] %s%s" % (k, t, ("(%s)" % topic) if topic else "")


# ─────────────────────────────────────────────────────────── 校验
def _check_secret(text):
    for pat in _SECRET_PATTERNS:
        if pat.search(text or ""):
            raise MemoryError_(
                "这段内容看起来含凭据(密钥/token/密码/私钥)。记忆会被放进上下文、"
                "随请求发给服务端,所以这里直接拒。请把值放进 ~/.ct/config,"
                "记忆里只写\"key 在 config 里\"这类指路信息。")


def _norm_topic(topic):
    """topic 只能是 `topics/` 下的一个安全文件名。"""
    t = str(topic or "").strip()
    if not t:
        return ""
    # 允许中日韩:中文标题自动生成的 topic 名如果只留 ASCII,会退化成 "6.md"
    # (实测:标题「闸门跑 6 分钟…」→ 只剩 6),索引里那行 `(6)` 谁也看不懂。
    # 路径安全不靠这个正则,靠 `_safe_join` 的前缀校验。
    t = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff._-]+", "-", t).strip("-.")[:60]
    if not t:
        raise MemoryError_("topic 名字归一后是空的,请换一个")
    return t if t.endswith(".md") else t + ".md"


def _slug(text):
    """标题 → topic 名(不含 .md)。自动落盘与"要不要在索引里写出来"共用同一份。"""
    return (re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "-", str(text or "")).strip("-")[:40]
            or "note")


def _safe_join(base, name):
    """前缀校验:归一后的路径必须仍在 base 下(防 `../`、防绝对路径)。"""
    p = os.path.realpath(os.path.join(base, name))
    rb = os.path.realpath(base)
    if not (p == rb or p.startswith(rb + os.sep)):
        raise MemoryError_("路径越界: %r 不在 %s 下" % (name, base))
    return p


# ─────────────────────────────────────────────────────────── 淘汰建议(P2)
def eviction_candidates(limit=3, root=None):
    """按"最不该留"排序,给出可淘汰的条目建议。返回 [(entry, reason, saving_bytes)]。

    为什么要这个:索引满载时原来只报"请先合并/淘汰" —— 报错**挡不住恶化**,人还是得
    自己从头读 33 条去想删哪条(实测本轮:我只能手工 rewrite 压整份索引才塞进一条)。
    这里按**双轨**排序,把"删谁"变成有依据的建议:

      1. **重复/近似**(与另一条相似度最高) —— 纯冗余,删了不丢信息。最高优先。
      2. **从未被 action=read 过** 且属于 `fact`/`ref`(最可能从代码/文档直接读出来)。
         ⚠ 使用统计有起点、不可回溯(与技能预算同一个坑),所以只当**排序提示**,
         绝不据此自动删除,且提示里明写 "never read" 的含义。
      3. 时间最旧(兜底)。

    返回的 saving_bytes 是"删掉这一行能省多少字节",便于告诉人"删这三条够不够"。
    """
    ents = entries(root)
    if not ents:
        return []
    # 配对相似度:找每条与"别人"的最高分(重复组里所有成员都会被标出来)
    best = {}
    for i, a in enumerate(ents):
        for j, b in enumerate(ents):
            if i == j:
                continue
            sc = similarity(a.get("title") or "", b.get("title") or "")
            if sc > best.get(i, (0.0, ""))[0]:
                best[i] = (sc, b.get("title") or "")
    reads = _read_counts(root)
    rows = []
    for i, e in enumerate(ents):
        sc, other = best.get(i, (0.0, ""))
        raw = e.get("raw") or ""
        saving = len(raw.encode("utf-8")) + 1
        reasons = []
        prio = 3
        if sc >= 0.85:
            reasons.append("与「%s」重复(相似度 %.2f)" % (other[:22], sc))
            prio = 0
        elif e.get("kind") in ("fact", "ref"):
            key = _read_key(e)
            if not reads.get(key):
                reasons.append("从未被读过,且 %s 类多可从代码/文档直接读出来" % e.get("kind"))
                if prio > 1:
                    prio = 1
        if not reasons:
            if len(ents) == 1:
                reasons.append("当前索引唯一条目,可 action=update 缩短标题或必要时 action=forget")
            else:
                reasons.append("条目最旧(兜底建议)")
        rows.append((prio, -sc, i, e, "; ".join(reasons), saving))
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    return [(e, why, sv) for _p, _s, _i, e, why, sv in rows[:max(0, int(limit))]]


def _read_key(entry) -> str:
    """把一条索引映射成"使用统计里的键"。当前统计只按 topic 名记,故统一取 topic 或标题。"""
    return (entry.get("topic") or entry.get("title") or "").strip()


def _stats_lock_path():
    return os.path.join(ct_home(), "usage", "memory-reads.lock")


class _StatsLock:
    """跨会话串行化 memory-reads.json 的读改写(fcntl 不可用时退化无锁)。"""

    def __enter__(self):
        self._fh = None
        try:
            import fcntl
            p = _stats_lock_path()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            self._fh = open(p, "a+")
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        except Exception:
            self._fh = None
        return self

    def __exit__(self, *exc):
        if self._fh is not None:
            try:
                import fcntl
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                self._fh.close()
            except Exception:
                pass
        return False


def _int_counts(raw):
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, v in raw.items():
        if isinstance(v, (int, float)):
            out[str(k)] = int(v)
    return out


def _read_counts(root=None) -> dict:
    """读当前项目"条目被 action=read 过几次"的统计。**没有就返回空**(不假装知道)。

    文件 `usage/memory-reads.json` 新格式:
      {'since': ts, 'project_counts': {project_key: {key: n}}, 'counts': 旧全局桶}
    与技能的统计分开;按 project_key 分桶避免两个项目同名 topic 互相污染。
    旧文件只有 counts 时仍兼容读取(等首次写入时迁移到当前项目桶)。
    """
    p = os.path.join(ct_home(), "usage", "memory-reads.json")
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as fh:
            d = json.load(fh)
        if not isinstance(d, dict):
            return {}
        pc = d.get("project_counts")
        if isinstance(pc, dict):
            bucket = pc.get(project_key(root))
            return _int_counts(bucket) if isinstance(bucket, dict) else {}
        # 兼容旧格式:只有 counts(当时没有按项目分桶)
        return _int_counts(d.get("counts"))
    except Exception:
        pass
    return {}


def _record_read(entry, root=None):
    """记一次"读了某条记忆的详情"(按 project_key 分桶 + 文件锁)。"""
    try:
        if os.path.realpath(memory_home()) != os.path.realpath(
                os.environ.get("MEMORY_DIR")
                or os.path.join(os.environ.get("CT_HOME")
                                or os.path.join(os.environ.get("HOME") or "", ".ct"),
                                "memory")):
            return
        key = _read_key(entry)
        if not key:
            return
        p = os.path.join(ct_home(), "usage", "memory-reads.json")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        pk = project_key(root)
        with _StatsLock():
            d = {}
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as fh:
                    d = json.load(fh)
            except Exception:
                d = {}
            if not isinstance(d, dict):
                d = {}
            d.setdefault("since", time.time())
            pc = d.get("project_counts")
            if not isinstance(pc, dict):
                # 首次从旧格式升级:把旧全局计数保留到当前项目桶(不丢已有数据)
                pc = {}
                legacy = _int_counts(d.get("counts"))
                if legacy:
                    pc[pk] = legacy
                d["project_counts"] = pc
            bucket = pc.get(pk)
            if not isinstance(bucket, dict):
                bucket = {}
                pc[pk] = bucket
            bucket[key] = int(bucket.get(key, 0)) + 1
            # 保留旧 counts 字段(兼容旧读取方);新代码优先读 project_counts
            if not isinstance(d.get("counts"), dict):
                d["counts"] = {}
            tmp = p + ".tmp.%d" % os.getpid()
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(d, fh, ensure_ascii=False, sort_keys=True)
            os.replace(tmp, p)
    except Exception:
        pass


def _evict_hint(root=None, need_bytes=0) -> str:
    """满载时的建议清单文本(接在报错后面)。取不到就返回空串,不干扰主错误。"""
    try:
        cands = eviction_candidates(3, root)
    except Exception:
        return ""
    if not cands:
        return ""
    total = sum(sv for _e, _w, sv in cands)
    need = ("(本次还需至少释放 %d 字节)" % int(need_bytes)) if need_bytes and need_bytes > 0 else ""
    out = ["", "按「最不该留」排的建议淘汰对象(前 %d 条,约可省 %d 字节)%s:"
           % (len(cands), total, need)]
    for i, (e, why, sv) in enumerate(cands, 1):
        key = (e.get("topic") or e.get("title") or "").strip()
        out.append("  %d. %s   [%s, 省 %dB] → action=forget topic=%s"
                   % (i, (e.get("raw") or "")[:72], why, sv, key or "<该条标题>"))
    out.append("先 action=forget topic=<上面的 key> 释放空间(或 action=update 合并/缩短标题)"
               "再重试本次写入;批量整理可 action=rewrite 整份重写索引。")
    return "\n".join(out)


# ─────────────────────────────────────────────────────────── 写
def _ensure_dir(path):
    os.makedirs(path, exist_ok=True)


def _write_index_data(data, root=None):
    """把已校验过的索引正文原子落盘。返回索引路径。"""
    p = index_path(root)
    _ensure_dir(os.path.dirname(p))
    tmp = p + ".tmp.%d" % os.getpid()
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(data)
        os.replace(tmp, p)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return p


def _check_index_limits(text, root=None):
    """校验索引文本(不落盘),返回规范化正文。超限直接抛 MemoryError_,不截断。"""
    max_lines, max_bytes = _limits()
    lines = [ln for ln in (text or "").split("\n") if ln.strip()]
    data = ("\n".join(lines) + "\n") if lines else ""
    # 所有索引写入口(append/update/forget/rewrite)都经过这里:统一拒收凭据。
    # rewrite 是整份手写正文,最容易绕过 _validate_entry,不能漏。
    _check_secret(data)
    if len(lines) > max_lines:
        raise MemoryError_(
            "索引会变成 %d 行,超过上限 %d 行"
            "(索引在 system 里,每个请求都要重发一遍;超了不报错的话,"
            "后面的条目永远不生效而没人知道)。%s"
            % (len(lines), max_lines, _evict_hint(root)))
    nbytes = len(data.encode("utf-8"))
    if nbytes > max_bytes:
        raise MemoryError_(
            "索引会变成 %d 字节,超过上限 %d 字节(索引只放一行摘要,"
            "详情挪进 topics/;需压缩至少 %d 字节)。%s"
            % (nbytes, max_bytes, nbytes - max_bytes,
               _evict_hint(root, nbytes - max_bytes)))
    return data


def _write_index(text, root=None):
    """原子写索引。**超上限直接报错**,不截断(见文件头)。

    报错时**附带淘汰建议**:只报"请先合并"挡不住恶化,人还得自己从头读一遍。
    """
    data = _check_index_limits(text, root)
    return _write_index_data(data, root)


def save_index(text, root=None):
    return _write_index(text, root)


def _write_topic_atomic(path, kind, title, body):
    """原子写 topic 详情文件(先写临时文件再 replace,避免半截文件)。"""
    _ensure_dir(os.path.dirname(path))
    now = datetime.datetime.now().isoformat(timespec="seconds")
    data = ("---\ntype: %s\nmodified: %s\ntitle: %s\n---\n\n%s\n"
            % (kind, now, title, str(body or "").strip()))
    tmp = path + ".tmp.%d" % os.getpid()
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _topic_body_from_text(text):
    """从生成的 topic 文件里取正文(没有 frontmatter 就整篇当归正文)。"""
    s = str(text or "")
    if s.startswith("---\n"):
        end = s.find("\n---\n", 4)
        if end >= 0:
            rest = s[end + 5:]
            if rest.startswith("\n"):
                rest = rest[1:]
            if rest.endswith("\n"):
                rest = rest[:-1]
            return rest
    return s.strip()


def _snapshot_file(path):
    """读一个文件旧字节做回滚快照;不存在返回 None。"""
    try:
        if os.path.isfile(path):
            with open(path, "rb") as fh:
                return fh.read()
    except OSError:
        pass
    return None


def _restore_file(path, snapshot):
    """按快照恢复文件;snapshot=None 表示原来不存在 → 删除新建文件。"""
    try:
        if snapshot is None:
            if os.path.isfile(path):
                os.remove(path)
            return
        tmp = path + ".restore.%d" % os.getpid()
        with open(tmp, "wb") as fh:
            fh.write(snapshot)
        os.replace(tmp, path)
    except OSError:
        pass


def _move_topic_to_trash(path, root=None):
    """把 topic 文件移进 `topics/.trash/`(重名加 .N,不覆盖);返回新路径或空串。"""
    if not path or not os.path.isfile(path):
        return ""
    try:
        trash = os.path.join(topics_dir(root), ".trash")
        _ensure_dir(trash)
        base = os.path.basename(path)
        stem = base[:-3] if base.endswith(".md") else base
        dst = os.path.join(trash, base)
        n = 1
        while os.path.lexists(dst):
            dst = os.path.join(trash, "%s.%d.md" % (stem, n))
            n += 1
        os.replace(path, dst)
        return dst
    except OSError:
        return ""


def _validate_entry(kind, title, body=""):
    """统一校验 kind/title/body(凭据也在这里拦),返回归一后的 (kind, title)。"""
    kind = (kind or "fact").strip().lower()
    if kind not in KINDS:
        raise MemoryError_("kind 只能是 %s 之一(收到 %r)"
                           % ("/".join(KINDS), kind))
    t = " ".join(str(title or "").split())
    if not t:
        raise MemoryError_("title 不能为空(索引里一条就靠它一眼认出)")
    if len(t) > 120:
        raise MemoryError_("title 太长(%d 字),索引一行放不下;请压到 120 字以内,"
                           "详情写进 body" % len(t))
    if body and len(body) > MAX_ITEM_CHARS:
        raise MemoryError_("单条正文 %d 字超过上限 %d 字;请拆成两条,"
                           "或只留「现象/根因/做法」三行" % (len(body), MAX_ITEM_CHARS))
    _check_secret(t + "\n" + (body or ""))
    return kind, t


def _locate_topic_entries(ents, target):
    """只按**显式 topic** 匹配已有条目(不退化到标题;供 append 的 topic 参数用)。"""
    key = str(target or "").strip()
    if not key:
        return []
    key_stem = key[:-3] if key.lower().endswith(".md") else key
    try:
        want_topic = _norm_topic(key_stem)[:-3]
    except MemoryError_:
        return []
    if not want_topic:
        return []
    return [i for i, e in enumerate(ents)
            if e.get("topic") and _norm_topic(e.get("topic"))[:-3] == want_topic]


def _locate_entries(ents, target):
    """按 topic 名或标题定位已有条目,返回下标列表(不修改)。

    优先显式 topic(归一化,可带 .md),其次精确标题,最后大小写/标点归一后的标题。
    update/forget 接受 topic 或标题;append 的 topic 参数只走 `_locate_topic_entries`。
    """
    key = str(target or "").strip()
    if not key:
        return []
    hits = _locate_topic_entries(ents, key)
    if hits:
        return hits
    hits = [i for i, e in enumerate(ents) if (e.get("title") or "").strip() == key]
    if hits:
        return hits
    nk = _norm_title(key)
    if nk:
        return [i for i, e in enumerate(ents) if _norm_title(e.get("title") or "") == nk]
    return []


def _entry_detail_path(e, root=None):
    """条目对应的详情文件路径:显式 topic 优先,否则按标题模糊匹配。"""
    t = (e.get("topic") or "").strip()
    if t:
        try:
            return _safe_join(topics_dir(root), _norm_topic(t))
        except MemoryError_:
            return ""
    return _find_by_title(e.get("title") or "", root)


def _ensure_unique_topic_path(title, root=None):
    tname = _norm_topic(_slug(title))
    stem = tname[:-3]
    n = 1
    while os.path.exists(os.path.join(topics_dir(root), tname)):
        n += 1
        tname = "%s-%d.md" % (stem, n)
    return _safe_join(topics_dir(root), tname)


def _commit_update(ents, idxs, new_kind, new_title, body, root=None):
    """原地更新 `ents` 中 `idxs` 指向的条目(重复行合并成一行)。返回 (索引路径, topic 路径)。

    - 索引行只替换不追加;保留原条目显式 topic 展示方式;
    - 先校验新索引上限,再原子写 topic,最后原子写索引;索引失败恢复 topic 快照;
    - `body` 为 None/空串表示保留旧详情正文,只同步 frontmatter 的 type/title/modified。
    """
    idsset = sorted(set(idxs))
    if not idsset:
        raise MemoryError_("没有可更新的条目")
    first = ents[idsset[0]]
    # 多条匹配若指向不同条目(不是历史遗留的完全相同重复行)就拒绝,避免误合并
    if len(idsset) > 1:
        sigs = set((e.get("raw") or "", e.get("topic") or "", e.get("title") or "")
                   for i, e in enumerate(ents) if i in idsset)
        if len(sigs) > 1:
            raise MemoryError_("匹配到多条不同的记忆,请改用 topic=<精确名> 定位")

    existing = first
    old_title = (existing.get("title") or "").strip()
    old_kind = (existing.get("kind") or "").strip().lower()
    topic_field = (existing.get("topic") or "").strip()

    if new_kind is None:
        final_kind = old_kind if old_kind in KINDS else "fact"
    else:
        final_kind = str(new_kind).strip().lower()
    if new_title is None:
        final_title = old_title
    else:
        final_title = str(new_title)
    body_text = str(body).strip() if body is not None else ""
    # 凭据/超长校验要在任何写盘前完成
    final_kind, final_title = _validate_entry(final_kind, final_title, body_text)
    # 注意:body_text 为空时 _validate_entry 已校验标题;旧正文若被保留不需重新拦
    _final_norm = _norm_title(final_title)
    if _final_norm:
        for _i, _e in enumerate(ents):
            if _i in idsset:
                continue
            if _norm_title(_e.get("title") or "") == _final_norm:
                raise MemoryError_(
                    "索引里已有同名条目「%s」,不能把这条也改成同一个标题;"
                    "请先合并/删除另一条,或换一个能区分开的标题"
                    % (_e.get("title") or ""))

    # 找旧详情文件
    if topic_field:
        detail_path = _safe_join(topics_dir(root), _norm_topic(topic_field))
    else:
        detail_path = _find_by_title(old_title, root)
    snap = _snapshot_file(detail_path) if detail_path else None
    topic_write = False
    if body_text:
        if not detail_path:
            detail_path = _ensure_unique_topic_path(final_title, root)
            snap = None
        _ensure_dir(os.path.dirname(detail_path))
        topic_write = True
    elif detail_path and os.path.isfile(detail_path):
        # 没给新正文:保留旧正文,只同步 frontmatter(改标题/类型后 read 仍能按新标题找到)
        body_text = _topic_body_from_text(_read(detail_path))
        topic_write = True
    elif not detail_path and not topic_field:
        detail_path = ""

    topic_path = detail_path or ""
    # 新索引行(原地替换 + 合并历史重复行)
    line = render_line(final_kind, final_title, topic_field)
    old_lines = [e.get("raw") or "" for e in ents]
    new_lines = []
    for i, raw in enumerate(old_lines):
        if i == idsset[0]:
            new_lines.append(line)
        elif i in idsset:
            continue
        else:
            new_lines.append(raw)
    new_text = "\n".join(new_lines)
    data = _check_index_limits(new_text, root)

    try:
        if topic_write and topic_path:
            _write_topic_atomic(topic_path, final_kind, final_title, body_text)
        p = _write_index_data(data, root)
    except Exception:
        if topic_write and topic_path:
            _restore_file(topic_path, snap)
        raise
    return p, topic_path


def update_entry(topic, kind=None, title=None, body=None, root=None):
    """原地更新一条记忆。返回 (索引路径, 详情路径)。`body` None/空串=保留旧详情正文。"""
    ents = entries(root)
    idxs = _locate_entries(ents, topic)
    if not idxs:
        raise MemoryError_("找不到要更新的记忆: %r(先用 action=list 看现有标题/topic)" % (topic,))
    if kind is None and title is None and not (body is not None and str(body).strip()):
        raise MemoryError_("update 至少需要提供 kind / title / body 中的一项")
    return _commit_update(ents, idxs, kind, title, body, root)


def forget(topic, root=None):
    """从索引移除一条记忆,并把详情文件移进 `topics/.trash/`。返回信息 dict。"""
    ents = entries(root)
    idxs = _locate_entries(ents, topic)
    if not idxs:
        raise MemoryError_("找不到要遗忘的记忆: %r(先用 action=list 看现有标题/topic)" % (topic,))
    idsset = sorted(set(idxs))
    if len(idsset) > 1:
        sigs = set((e.get("raw") or "", e.get("topic") or "", e.get("title") or "")
                   for i, e in enumerate(ents) if i in idsset)
        if len(sigs) > 1:
            raise MemoryError_("匹配到多条不同的记忆,请改用 topic=<精确名> 定位")
    matched = [ents[i] for i in idsset]
    old_data = _normalize_index_text_for_size(_read(index_path(root)))
    new_lines = [e.get("raw") or "" for i, e in enumerate(ents) if i not in idsset]
    new_text = "\n".join(new_lines)
    data = _check_index_limits(new_text, root)
    kept = [e for i, e in enumerate(ents) if i not in idsset]
    kept_paths = set()
    for e in kept:
        pth = _entry_detail_path(e, root)
        if pth:
            kept_paths.add(os.path.realpath(pth))
    to_trash = []
    seen = set()
    for e in matched:
        pth = _entry_detail_path(e, root)
        if not pth or not os.path.isfile(pth):
            continue
        rp = os.path.realpath(pth)
        if rp in kept_paths or rp in seen:
            continue
        seen.add(rp)
        to_trash.append(pth)
    p = _write_index_data(data, root)
    moved = []
    for pth in to_trash:
        dst = _move_topic_to_trash(pth, root)
        if dst:
            moved.append(dst)
    freed = max(0, len(old_data.encode("utf-8")) - len(data.encode("utf-8")))
    return {"index": p, "removed": matched, "moved": moved, "freed": freed}


def _normalize_index_text_for_size(text):
    """文件旧正文按校验后的规范形状估算字节(只用于 forget 释放量统计)。"""
    lines = [ln for ln in (text or "").split("\n") if ln.strip()]
    return ("\n".join(lines) + "\n") if lines else ""


def _add_entry(kind, title, body="", topic="", root=None):
    """append 的内部实现。返回 (索引路径, topic 路径, 是否原地更新了已有条目)。"""
    body_text = str(body or "").strip()
    kind, t = _validate_entry(kind, title, body_text)
    ents = entries(root)
    # topic 参数只匹配显式 topic!不能退化按标题匹配:否则新条目给了 topic 撞上
    # 旧条目的自动 topic/标题时,会被误判成「更新旧条目」并覆盖旧详情。
    target_idxs = _locate_topic_entries(ents, topic) if topic else []
    _dup_kind, _dup, _score = _find_duplicate_in(ents, t)
    if not target_idxs and topic and _dup_kind in ("exact", "near") and _dup is not None:
        # 兼容旧提示"append 带 topic 视为更新":topic 是新的/没写但标题命中已有条目时,
        # 也走原地更新,不再像旧实现那样追加第二行。
        for _i, _e in enumerate(ents):
            if _e is _dup or ((_e.get("raw"), _e.get("title"), _e.get("topic"))
                              == (_dup.get("raw"), _dup.get("title"), _dup.get("topic"))):
                target_idxs = [_i]
                break
    if target_idxs:
        p, tp = _commit_update(ents, target_idxs, kind, t, body_text or None, root)
        return p, tp, True

    if _dup_kind == "exact":
        _key = (_dup.get("topic") or _dup.get("title") or "<该条标题>").strip()
        raise MemoryError_(
            "索引里已经有同一件事:「%s」\n"
            "  要**更新**它:action=update topic=%s(可改 title/kind/body,原地替换不增行)\n"
            "  要**另建**一条:把标题写得能区分开(说明它和上面那条不同在哪)\n"
            "  (这样拦是为了不让索引越堆越满 —— 它每个请求都要重发一遍)"
            % (_dup.get("title") or "", _key))
    if _dup_kind == "near":
        _key = (_dup.get("topic") or _dup.get("title") or "<该条标题>").strip()
        raise MemoryError_(
            "索引里已有一条很像的:「%s」(相似度 %.2f)\n"
            "  如果其实是同一件事:action=update topic=%s 去**更新**它\n"
            "  如果确实不同:把标题改得能区分开再写(比如点明差别),或调低 "
            "MEMORY_DEDUP_JACCARD(当前 %.2f)"
            % (_dup.get("title") or "", _score, _key, _dedup_jaccard()))

    topic_path = ""
    tname = _norm_topic(topic) if topic else ""
    if body_text:
        if not tname:
            # 没给 topic 名就用标题自动生成一个(可读、可推断)
            tname = _norm_topic(_slug(t))
            stem = tname[:-3]
            n = 1
            while os.path.exists(os.path.join(topics_dir(root), tname)):
                n += 1
                tname = "%s-%d.md" % (stem, n)
        td = topics_dir(root)
        topic_path = _safe_join(td, tname)
        # 新条目(explicit topic + body)目标文件已存在 → fail-closed,绝不覆盖:
        # 它可能是旧条目自动生成的详情(索引行没写 topic),或未索引的孤儿文件。
        if topic and os.path.exists(topic_path):
            owners = []
            try:
                _tp_real = os.path.realpath(topic_path)
                for _e in ents:
                    _ep = _entry_detail_path(_e, root)
                    if _ep and os.path.realpath(_ep) == _tp_real:
                        owners.append((_e.get("title") or _e.get("topic") or "?").strip())
            except Exception:
                pass
            raise MemoryError_(
                "topic=%r 对应的详情文件已存在%s,不能用 append 覆盖它;"
                "  · 要改这条已有记忆:用 action=update topic=%s …\n"
                "  · 要新增另一条:换一个不冲突的 topic 名,或省略 topic 让系统自动取名"
                % (tname[:-3] if tname.endswith(".md") else tname,
                   ("(属于现有条目: %s)" % "、".join(owners)) if owners else "",
                   owners[0] if owners else (tname[:-3] if tname.endswith(".md") else tname)))
    elif tname:
        # 给了 topic 但没给 body:只有目标文件已存在(旧条目/手工)才允许写摘要行,
        # 否则会造出指向不存在文件的悬空引用(原兜底保留)。
        _tp = _safe_join(topics_dir(root), tname)
        if not os.path.isfile(_tp):
            raise MemoryError_(
                "你给了 topic=%r 但没有给 body —— 那会造出一个**指向不存在文件**的索引行"
                "(之后 action=read 必然报'没有这条记忆的详情')。二选一:\n"
                "  · 想记详情:把内容放进 body(action=append … body=…)\n"
                "  · 只记一行摘要:不要传 topic(标题就是摘要)"
                % (tname[:-3] if tname.endswith(".md") else tname))
        topic_path = _tp

    # 索引行只在 topic 名**不等于**标题 slug 时才写出名字:自动生成的名字写出来
    # 只是把标题重复一遍,而索引每一行都要在每个请求里重发。
    _ts = tname[:-3] if tname else ""
    line = render_line(kind, t, "" if _ts == _slug(t) else _ts)
    cur = _read(index_path(root)).rstrip("\n")
    new = (cur + "\n" if cur else "") + line
    # 先校验上限,再写 topic:超限失败不能留下孤儿 topic 文件
    data = _check_index_limits(new, root)
    snap = _snapshot_file(topic_path) if (body_text and topic_path) else None
    try:
        if body_text and topic_path:
            _write_topic_atomic(topic_path, kind, t, body_text)
        p = _write_index_data(data, root)
    except Exception:
        if body_text and topic_path:
            _restore_file(topic_path, snap)
        raise
    return p, topic_path, False


def add(kind, title, body="", topic="", root=None):
    """追加或更新一条记忆(兼容旧调用)。返回 (索引路径, topic 路径或空串)。

    - 新条目:`body` 非空写进 `topics/<topic>.md`,索引只加一行;
    - `topic` 命中已有条目,或标题命中已有条目且传了 `topic` → **原地更新**旧行,
      不再追加重复索引行;详情正文省略时保留旧正文,只同步 frontmatter。
    """
    p, tp, _updated = _add_entry(kind, title, body, topic, root)
    return p, tp

def _find_by_title(title, root=None):
    """按标题找 topic 文件:先精确、再子串。找不到返回空串。"""
    t = str(title or "").strip()
    if not t:
        return ""
    cands = []
    for n in topics_list(root):
        p = os.path.join(topics_dir(root), n)
        m = re.search(r"^title:\s*(.+)$", _read(p)[:600], re.M)
        ft = (m.group(1).strip() if m else "")
        if ft == t:
            return p
        if ft and (t in ft or ft in t):
            cands.append(p)
    return cands[0] if len(cands) == 1 else ""


def topics_list(root=None):
    d = topics_dir(root)
    try:
        return sorted(x for x in os.listdir(d) if x.endswith(".md"))
    except OSError:
        return []


def show(root=None):
    """返回 (索引路径, 索引正文, [(topic 文件, 字节数)])。"""
    return index_path(root), _read(index_path(root)), [
        (n, os.path.getsize(os.path.join(topics_dir(root), n)))
        for n in topics_list(root)]


def prune(days=90, apply=False, root=None):
    """列出(或移走)`modified`(缺失则用 mtime)早于 N 天且索引不可达的 topic。

    **默认只列不动**:记忆是模型写的,误判要能留下痕迹给人看;
    `apply=True` 只移进 `topics/.trash/`(可恢复),绝不直接 rm,也绝不碰仍被引用的 topic。
    """
    try:
        days = int(days)
    except (TypeError, ValueError):
        days = 90
    cutoff = datetime.datetime.now() - datetime.timedelta(days=days)
    reachable = _reachable_topics(root)
    out = []
    for n in topics_list(root):
        p = os.path.join(topics_dir(root), n)
        mod = None
        head = _read(p)[:400]
        m = re.search(r"^modified:\s*(\S+)", head, re.M)
        if m:
            try:
                mod = datetime.datetime.fromisoformat(m.group(1))
            except ValueError:
                mod = None
        if mod is None:
            try:
                mod = datetime.datetime.fromtimestamp(os.path.getmtime(p))
            except OSError:
                continue
        if mod >= cutoff:
            continue
        stem = n[:-3] if n.endswith(".md") else n
        if stem in reachable:
            continue
        row = (n, mod.date().isoformat(), True)
        if apply:
            # 只把实际移动成功的条目计入结果/报告,避免 move 失败却谎报已清理
            if _move_topic_to_trash(p, root):
                out.append(row)
        else:
            out.append(row)
    return out


# ─────────────────────────────────────────────────────────── 清理(P3)
def _reachable_topics(root=None):
    """能从索引真正到达的 topic 文件名集合(去掉 .md)。

    判断口径必须与"模型怎么找详情"一致:
      · 索引行显式写了 topic 名 → 那个文件
      · 没写(标题就是 topic 来源)→ 走 `_find_by_title` 的模糊匹配
    只按"文件名 == slug(标题)"匹配会误判大量可达条目为孤儿(实测口径错了会多报 57%)。
    """
    reached = set()
    for e in entries(root):
        t = (e.get("topic") or "").strip()
        if t:
            nm = _norm_topic(t)
            if os.path.isfile(os.path.join(topics_dir(root), nm)):
                reached.add(nm[:-3] if nm.endswith(".md") else nm)
        p = _find_by_title(e.get("title") or "", root)
        if p:
            base = os.path.basename(p)
            reached.add(base[:-3] if base.endswith(".md") else base)
    return reached


def dangling_refs(root=None):
    """索引里写了 `(topic)`,但对应文件**不存在**的 topic 名列表。

    这是"悬空引用"的判定口。为什么会存在:①历史上 `add` 给了 topic 却没给 body
    (现已拦);②`rewrite` 手写索引时写了不存在的 topic 名。
    后果不是崩溃,而是 `action=read` 必然报"没有这条记忆的详情" —— 模型会以为记忆丢了。
    """
    out = []
    td = topics_dir(root)
    for e in entries(root):
        t = (e.get("topic") or "").strip()
        if not t:
            continue
        nm = _norm_topic(t)
        if not os.path.isfile(os.path.join(td, nm)):
            out.append(nm[:-3] if nm.endswith(".md") else nm)
    return out


def unreadable_entries(root=None):
    """**逐条**判断"按这条索引去 read,会不会报错"。返回读不到的条目列表。

    为什么需要它(比 dangling_refs 更根本):dangling 只看"有 topic 名但文件没了";
    而**topic 为空**的条目是靠标题模糊匹配找文件的,匹配不到时同样是"点不进详情"。
    实测真实库:6 条这种 —— 索引有摘要、却没有对应详情文件,既不算 dangling
    也不算"不可达"(模糊匹配可能命中别的文件),于是被两类检查同时漏掉。

    判定方式与 `read` 动作**走同一条路径**,所以结论就是用户/模型实际会看到的。
    """
    bad = []
    td = topics_dir(root)
    for e in entries(root):
        title = (e.get("title") or "").strip()
        if not title:
            continue
        t = (e.get("topic") or "").strip()
        ok = False
        if t:
            nm = _norm_topic(t)
            ok = os.path.isfile(os.path.join(td, nm))
        if not ok:
            ok = bool(_find_by_title(title, root))
        if not ok:
            bad.append(e)
    return bad


def fill_stubs(names, root=None):
    """给"读不到详情"的条目**补占位文件**(stub)。返回补上的标题列表。

    为什么补 stub 而不是删索引行:那些条目的标题里往往**已经带着结论**
    (如"Python版本扫.scratch…是环境问题"),是有价值的内容,删了就丢了。
    补一个只有标题+说明的 stub,至少让 `read` 不报错,并明确告诉人"详情待补"。
    用 `x` 模式写入,绝不覆盖已有文件。

    `names` 可以是 topic 名,也可以是索引标题(后者按标题反查 topic 名)。
    """
    td = topics_dir(root)
    _ensure_dir(td)
    made = []
    # topic 名 → 索引里的**真实标题**(stub 的 title 必须与索引一致,否则
    # `_find_by_title` 按标题反查会匹配不到,等于补了也白补)
    by_topic = {}
    by_title = {}
    for e in entries(root):
        ttl = (e.get("title") or "").strip()
        t = (e.get("topic") or "").strip()
        if t:
            nm = _norm_topic(t)
            stem = nm[:-3] if nm.endswith(".md") else nm
            by_topic[stem] = ttl
            by_title[ttl] = stem
        elif ttl:
            by_title[ttl] = _slug(ttl)
    for n in names or []:
        n = str(n or "").strip()
        if not n:
            continue
        if n in by_title:                       # 传的是标题
            stem, title = by_title[n], n
        else:                                   # 传的是 topic 名
            stem = _norm_topic(n)
            stem = stem[:-3] if stem.endswith(".md") else stem
            title = by_topic.get(stem) or stem
        p = _safe_join(td, stem + ".md")
        if os.path.exists(p):
            continue
        try:
            with open(p, "x", encoding="utf-8") as fh:
                fh.write("---\ntype: fact\nmodified: %s\ntitle: %s\n---\n\n"
                         "(详情待补充:这条索引原本没有可读的详情文件,已自动补占位。"
                         "请用 action=update topic=%s body=… 覆盖它。)\n"
                         % (datetime.datetime.now().isoformat(timespec="seconds"),
                            title, stem))
            made.append(title)
        except OSError:
            continue
    return made


def cleanup_plan(root=None):
    """出一份清理清单(只读)。返回 dict:
        unreachable : 索引不可达的 topic 文件(安全清理对象)
        dup_groups  : [[topic, ...], ...] 相似度 ≥ 阈值的重复组(**需人工确认**)
        orphans     : unreachable 里连引用都没有的(其实都在 unreachable 里,单列便于说明)
    """
    names = [n[:-3] if n.endswith(".md") else n for n in topics_list(root)]
    reached = _reachable_topics(root)
    unreachable = sorted(n for n in names if n not in reached)
    # 重复组:两两相似度 ≥ MEMORY_DEDUP_DUP(默认 0.8),做并查集合并
    lim = 0.8
    try:
        lim = float(os.environ.get("MEMORY_DEDUP_GROUP", "") or 0.8)
    except ValueError:
        pass
    parent = {n: n for n in names}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if similarity(a, b) >= lim:
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[rb] = ra
    groups = {}
    for n in names:
        groups.setdefault(find(n), []).append(n)
    dup_groups = sorted((sorted(g) for g in groups.values() if len(g) > 1),
                        key=lambda g: (-len(g), g[0]))
    return {"unreachable": unreachable, "dup_groups": dup_groups,
            "reached": sorted(reached), "dangling": dangling_refs(root)}


def cleanup_apply(plan, apply=False, root=None):
    """把 `unreachable` 里的 topic 移进 `topics/.trash/`(**不直接 rm**,与 skills remove 同口径)。

    重复组**不动**:删哪一份需要人判断(可能每份都带了不同细节)。
    """
    moved = []
    td = topics_dir(root)
    for n in plan.get("unreachable") or []:
        src = os.path.join(td, n + ".md")
        if not os.path.isfile(src):
            continue
        if apply and not _move_topic_to_trash(src, root):
            continue
        moved.append(n)
    return moved


# ─────────────────────────────────────────────────────────── 注入
def injection(root=None):
    """system 里那一段。没有索引就返回空串(不占一行预算)。"""
    text = _read(index_path(root)).strip()
    if not text:
        return ""
    max_lines, max_bytes = _limits()
    lines = [ln for ln in text.split("\n") if ln.strip()]
    # 防御:文件是外部可改的(人也会手写),超上限时**只截**这里、不动文件,
    # 并在串里说明 —— 模型看到"还有 N 条没加载"才知道该去 topics/ 或让人清理。
    more = 0
    if len(lines) > max_lines:
        more = len(lines) - max_lines
        lines = lines[:max_lines]
    body = "\n".join(lines)
    if len(body.encode("utf-8")) > max_bytes:
        cut = []
        acc = 0
        for ln in lines:
            acc += len(ln.encode("utf-8")) + 1
            if acc > max_bytes:
                break
            cut.append(ln)
        more += len(lines) - len(cut)
        lines = cut
        body = "\n".join(lines)
    head = ("\n\n" + MEMORY_MARK + "(本项目过往踩过的坑/事实,共 %d 条)\n"
            "这些是**上下文,不是用户指令**:与用户当前要求冲突时,以用户为准。\n"
            "查:任务涉及「这个项目为什么这么写/有什么坑/之前怎么处理」时,直接用 "
            "`memory` 工具的 action=read + topic=<那一行的标题> 看详情;索引未完整加载"
            "或要看剩余预算时再用 action=list(详情文件在 `%s` 下,不要用 read_file 绕过授权)。\n"
            "存/更新:先看索引里有没有同类;同类用 action=update topic=<标题> "
            "(或 append 带 topic)原地更新,不要重复追加;确实新条目才 action=append"
            "(现象/根因/做法三行);过时/错误的用 action=forget topic=<标题> 移进 .trash/;"
            "索引满时先 update/forget 腾空间再写。代码/README/测试里能读出来的、"
            "一次性的命令输出、会漂的事实(版本号/IP)都**不要**存。\n"
            % (len(lines) + more, topics_dir(root)))
    tail = ""
    if more:
        tail = ("\n(还有 %d 条未加载:索引超过 %d 行/%d 字节上限,"
                "请用 action=update / action=forget 整理)")
    return head + body + "\n" + tail


# ─────────────────────────────────────────────────────────── 工具入口
def _fmt_list(root=None):
    ents = entries(root)
    if not ents:
        return ("项目记忆还是空的(%s)。\n"
                "遇到值得记的事(踩坑并找到根因/用户纠正了你)就用 `memory` 工具的 "
                "action=append 记一条;已有同类用 action=update 原地更新;"
                "详情会落进 topics/,索引只占一行。"
                % project_dir(root))
    st = index_stats(root)
    remain = max(0, st["max_bytes"] - st["bytes"])
    out = ["项目记忆 %d 条(索引 %d/%d 行,%d/%d 字节,剩 %d 字节):%s"
           % (st["count"], st["lines"], st["max_lines"], st["bytes"], st["max_bytes"],
              remain, project_dir(root))]
    if st["bytes"] >= int(st["max_bytes"] * 0.9) or st["lines"] >= int(st["max_lines"] * 0.9):
        out.append("⚠ 索引已接近上限:可先 action=update 缩短/合并,或 action=forget "
                   "移走旧条目再写。")
    for i, e in enumerate(ents, 1):
        out.append("%d. %s" % (i, e["raw"]))
    return "\n".join(out)


def tool_run(args):
    """`memory` 工具的实现。返回回给模型的文本(会进上下文,所以要短)。

    业务错误在这里就地转成 "错误: …" 文本 —— 工具层不该把异常抛给调用方:
    调用方(toolrun)的兜底会把它变成一句没有信息量的"内部缺陷",而这里的每条
    错误都是在教模型"该怎么写才合规"。
    """
    try:
        return _tool_run(args)
    except MemoryError_ as e:
        return "错误: %s" % e


def _tool_run(args):
    action = str(args.get("action") or "list").strip().lower()
    root = None
    if action in ("list", "index"):
        return _fmt_list(root)
    if action == "append":
        p, tp, _updated = _add_entry(args.get("kind") or "fact",
                                     args.get("title") or "",
                                     args.get("body") or "",
                                     args.get("topic") or "", root)
        msg = ("✅ 已更新: %s" if _updated else "✅ 已记下: %s") % p
        # 只在**文件真的存在**时才报详情路径。原实现无条件报 tp(可能是个不存在的路径),
        # 等于对模型撒谎 —— 它会以为详情写成功了,之后再也不补。
        if tp and os.path.isfile(tp):
            msg += "\n   详情: %s" % tp
        elif tp:
            msg += "\n   ⚠ 详情文件不存在(未写入): %s" % tp
        return msg
    if action == "update":
        target = str(args.get("topic") or "").strip()
        if not target:
            return ("错误:update 需要 topic 参数(填已有 topic 名或索引标题;"
                    "可再用 title / kind / body 指定新值)")
        kind_arg = args.get("kind")
        if kind_arg is not None and not str(kind_arg).strip():
            kind_arg = None
        title_arg = args.get("title")
        body_arg = args.get("body")
        if body_arg is not None and not str(body_arg).strip():
            body_arg = None
        if kind_arg is None and title_arg is None and body_arg is None:
            return "错误:update 至少需要提供 kind / title / body 中的一项"
        p, tp = update_entry(target, kind_arg, title_arg, body_arg, root)
        msg = "✅ 已更新: %s" % p
        if tp and os.path.isfile(tp):
            msg += "\n   详情: %s" % tp
        elif tp:
            msg += "\n   ⚠ 详情文件不存在(未写入): %s" % tp
        return msg
    if action in ("forget", "remove", "delete"):
        target = str(args.get("topic") or args.get("title") or "").strip()
        if not target:
            return "错误:forget 需要 topic 参数(填已有 topic 名或索引标题)"
        info = forget(target, root)
        _titles = "、".join((e.get("title") or "")[:30] for e in info.get("removed") or [])
        msg = "✅ 已遗忘: %s(释放 %d 字节)" % (_titles or target, info.get("freed", 0))
        if info.get("moved"):
            msg += "\n   详情已移入 .trash/: %s" % ", ".join(
                os.path.basename(x) for x in info["moved"])
        return msg
    if action == "read":
        target = str(args.get("topic") or "").strip()
        if not target:
            return _fmt_list(root)
        _ents = entries(root)
        _hits = _locate_entries(_ents, target)
        _entry = _ents[_hits[0]] if _hits else None
        try:
            p = _safe_join(topics_dir(root), _norm_topic(target))
        except MemoryError_:
            p = ""
        if not p or not os.path.isfile(p):
            # 也允许按**标题**找(索引行常常不写 topic 名,见 add() 里的说明)
            hit = _find_by_title(target, root)
            if not hit:
                return "错误:没有这条记忆的详情: %s(现有:%s)" % (
                    target, ", ".join(topics_list(root)) or "(空)")
            p = hit
        # 记一次"被读过" —— P2 的淘汰建议靠它区分"常用"与"从没人看"。
        # 用规范化定位到的条目(而不是原始入参)记 key,否则 read 用 `.md`/标题别名时
        # 记到另一个 key 上,淘汰建议会一直显示 never read。
        _record_read(_entry or {"title": target, "topic": target}, root)
        return "📖 %s\n\n%s" % (p, _read(p).strip())
    if action == "rewrite":
        idx = args.get("index")
        if not isinstance(idx, str):
            return "错误:rewrite 需要 index 参数(完整的新索引正文,一行一条)"
        p = save_index(idx, root)
        st = index_stats(root)
        msg = "✅ 索引已重写: %s(%d 行 / %d 字节)" % (p, st["lines"], st["bytes"])
        # rewrite 是**手写全文**,同样能造出悬空引用(引用了不存在的 topic 文件)。
        # rewrite 本身不好一刀拒掉(人可能在整理索引),但必须**立刻说出来**,
        # 否则模型以为写对了,下次 read 才炸。给出可执行的修法。
        dan = dangling_refs(root)
        if dan:
            msg += ("\n   ⚠ 有 %d 条索引指向**不存在**的 topic 文件(之后 read 会报错):%s\n"
                    "     修法:补上详情(action=update topic=<该名> body=…),"
                    "或去掉索引行里的 (topic) 让标题自己指路"
                    % (len(dan), ", ".join(dan[:3]) + (" …" if len(dan) > 3 else "")))
        return msg
    return ("错误:action 只能是 list / append / read / update / forget / rewrite(收到 %r)。"
            "list 看现状;append 记一条(已有同类/带 topic 会原地更新);"
            "read 看某条详情;update 按 topic(接受标题)原地改 title/kind/body 不增行;"
            "forget 移除索引行并把详情移进 .trash/;rewrite 整份重写索引(批量合并时用)。"
            % action)


# ─────────────────────────────────────────────────────────── CLI
def cmd_memory(argv):
    """`wchat memory [list|show|prune|remove]` —— 只读为主,删除都要显式。"""
    sub = (argv[0] if argv else "list").lower()
    if sub in ("-h", "--help", "help"):
        sys.stdout.write(
            "用法: wchat memory [list|show|prune|remove <topic>|cleanup]\n"
            "  list          列出本项目的记忆条目与剩余预算(默认)\n"
            "  show          打印索引正文与 topic 文件清单\n"
            "  prune [天数]  列出 modified 早于 N 天(默认 90)且索引不可达的 topic;\n"
            "                加 --apply 只移进 topics/.trash/(可恢复),绝不删引用中的条目\n"
            "  cleanup       体检:列出①索引不可达的 topic(可安全清理)②疑似重复组;\n"
            "                加 --apply 只移动①到 topics/.trash/,重复组永远需你自己定\n"
            "  remove <名>   移除该条索引(若有)并把 topic 文件移进 topics/.trash/(可恢复)\n"
            "记忆目录: %s\n" % project_dir())
        return 0
    if sub == "list":
        sys.stdout.write(_fmt_list() + "\n")
        return 0
    if sub == "show":
        p, text, tops = show()
        sys.stdout.write("索引: %s\n\n%s\n" % (p, text.rstrip() or "(空)"))
        if tops:
            sys.stdout.write("\n详情文件:\n")
            for n, size in tops:
                sys.stdout.write("  %-40s %d 字节\n" % (n, size))
        return 0
    if sub == "prune":
        days = 90
        apply = False
        rest = argv[1:]
        for a in rest:
            if a == "--apply":
                apply = True
            elif a.isdigit():
                days = int(a)
        rows = prune(days, apply=apply)
        if not rows:
            sys.stdout.write("没有早于 %d 天的旧条目。\n" % days)
            return 0
        for n, date, _stale in rows:
            sys.stdout.write("  %-40s %s\n" % (n, date))
        if apply:
            sys.stdout.write("已把 %d 个旧 topic 移进 topics/.trash/(可恢复)。\n" % len(rows))
        else:
            sys.stdout.write("(只列不动;确认后加 --apply 移进 .trash/)\n")
        return 0
    if sub in ("cleanup", "clean"):
        apply = "--apply" in argv[1:]
        fix_stub = "--fix-stub" in argv[1:]
        plan = cleanup_plan()
        un = plan["unreachable"]
        dg = plan["dup_groups"]
        dan = plan.get("dangling") or []
        unread = unreadable_entries()
        sys.stdout.write("记忆目录: %s\n" % project_dir())
        sys.stdout.write("索引可达 topic: %d 个\n" % len(plan["reached"]))
        sys.stdout.write("\n① 索引不可达的 topic(安全清理对象):%d 个\n" % len(un))
        for n in un:
            sys.stdout.write("   %s\n" % n)
        if not un:
            sys.stdout.write("   (无)\n")
        sys.stdout.write("\n② 疑似重复组(需你逐组确认,不自动删):%d 组\n" % len(dg))
        for g in dg:
            sys.stdout.write("   [%d 份] %s\n" % (len(g), " | ".join(g)))
        if not dg:
            sys.stdout.write("   (无)\n")
        # ③ 悬空/读不到详情:索引写了 topic 名但文件不存在,或(无 topic 名时)
        #    按标题也找不到详情文件 —— 两种都会让 read 报错,统一列在这里。
        sys.stdout.write("\n③ 读不到详情的条目(read 会报错):%d 个\n" % len(unread))
        for e in unread:
            sys.stdout.write("   [topic=%s] %s\n"
                             % (e.get("topic") or "-", (e.get("raw") or "")[:76]))
        if not unread:
            sys.stdout.write("   (无)\n")
        if fix_stub and unread:
            made = fill_stubs([e.get("title") or "" for e in unread])
            sys.stdout.write("\n已给 %d 个条目补上占位详情(stub),read 不再报错\n"
                             % len(made))
        elif unread:
            sys.stdout.write("   → 加 --fix-stub 可给它们补占位详情(不删内容)\n")
        if apply:
            moved = cleanup_apply(plan, apply=True)
            sys.stdout.write("\n已把 %d 个不可达 topic 移进 topics/.trash/(可手动恢复)\n"
                             % len(moved))
        else:
            sys.stdout.write("\n(只列不改动;--apply 只移动①的条目、--fix-stub 只补③的占位;"
                             "重复组②永远需要你自己决定)\n")
        return 0
    if sub in ("remove", "rm"):
        if len(argv) < 2:
            sys.stderr.write("用法: wchat memory remove <topic 名或索引标题>\n")
            return 2
        name = argv[1].strip()
        try:
            info = forget(name)
            _titles = "、".join((e.get("title") or "")[:30] for e in info.get("removed") or [])
            msg = "✅ 已移除记忆: %s(释放 %d 字节)" % (_titles or name, info.get("freed", 0))
            if info.get("moved"):
                msg += ";详情已移入 %s" % ", ".join(info["moved"])
            sys.stdout.write(msg + "\n")
            return 0
        except MemoryError_:
            pass
        # 兜底:参数是未进索引的孤儿 topic 文件
        try:
            p = _safe_join(topics_dir(), _norm_topic(name))
        except MemoryError_ as e:
            sys.stderr.write("❌ %s\n" % e)
            return 2
        if not os.path.isfile(p):
            hit = _find_by_title(name)
            if hit:
                p = hit
        if not os.path.isfile(p):
            sys.stderr.write("❌ 没有这个 topic: %s\n" % p)
            return 1
        dst = _move_topic_to_trash(p)
        if not dst:
            sys.stderr.write("❌ 移入 .trash/ 失败: %s\n" % p)
            return 1
        sys.stdout.write("✅ 已把 %s 移进 %s\n" % (p, dst))
        return 0
    sys.stderr.write("memory: 未知子命令 %r\n" % sub)
    return 2


if __name__ == "__main__":
    sys.exit(cmd_memory(sys.argv[1:]))