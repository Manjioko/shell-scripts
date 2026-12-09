"""skill —— 技能目录扫描与前置解析(迁移自 wchat.sh 的 scan_skills)。

只负责"扫目录 + 解析 frontmatter → 拼出 `- 名: 描述` 列表"这一层(纯文件 IO),
**不含**注入(改 messages 的 inject_skills 留 bash)。

`injection()` 是给 system 用的**薄包装**:在扫出来的清单前加一行标题。标题不是装饰 ——
`read_skill` 的工具描述与"技能不存在"的报错都写着"见系统消息中的**可用技能列表**",
没有这行标题它们就是**悬空引用**(模型照着去找,找不到)。它同时是
`session.save_history` 存盘时剥离注入段的锚点(`SKILLS_MARK`),两处共用同一个常量。

解析口径(与 bash 旧实现逐条对齐,tests/py_channel_test.sh 的 parity 钉住):
  · 只认 `*/SKILL.md`;`ls -t` 语义 = 按 mtime 降序(并列按路径升序,近似 ls 的 tie);
  · frontmatter 在首对 `---` 之间;`name:`/`description:` 后**紧跟**的缩进行并入 description;
  · name 缺失用**目录名**兜底;description 缺失(没有检索价值)**跳过注入**;
  · description 先压空白成单空格再 strip,最后按 `SKILL_DESC_CHARS`(**字符**,不是字节)截断;
    截断保留**头 65% + … + 尾 35%** 并优先切在句子边界(见 docs/skills-budget.md);
  · SKILLS_DIR_EXTERNAL=1 时,SKILL.md 或其目录是符号链接的条目一律跳过
    (列表侧与 tool_read_skill 的读全文侧必须一起堵,只堵一侧 = 凭记忆还能读)。

退出码(见 `_contract`):
  0  成功,列表写 stdout
  1  未知子命令

用法:
  python3 -m wchat_py.skill scan <skills_dir> <max_inject> <desc_max> <external 0|1>
  python3 -m wchat_py.skill injection <skills_dir> <max_inject> <desc_max> <external 0|1>
  python3 -m wchat_py.skill read <name> <skills_dir> <read_max_chars> <external 0|1>  # -> {content,status}
"""

from __future__ import annotations

import glob
import json
import os
import re
import sys
import time

from . import _contract

# POSIX [:space:] 的 ASCII 面;行内不会有 \n。
_WS = " \t\r\f\v"
_WS_RUN = re.compile("[" + _WS + "]+")
_INDENT = re.compile("[" + _WS + "]")

# YAML 块/折叠标量的**指示符本身**:`>`, `>-`, `>+`, `|`, `|-`, `|2`, `>-2` 之类。
#
# 为什么必须专门认它:第三方技能的 `description` 大量写成
#     description: >-
#       第一行…
#       第二行…
# 这是 YAML 的"折叠成单行"。我们本来就不是完整 YAML 解析器,但续行已经由
# `elif in_desc and _INDENT.match(line)` 一条条拼进来了 —— 拼出来的**正好**是折叠
# 后的效果,唯一漏掉的就是 `>-` 这两个字符本身会原样留在 desc 开头。
# 不摘掉它的后果不是"报错",而是**注入出去一行明显坏掉的东西**:
#     - automator: >- 小程序/小游戏页面自动化:点击、输入…
# 3 个字节的噪音 + 一个看着像"转义漏了"的假故障(实测:微信开发者工具导出的
# 9 个技能里有 8 个是这种写法,几乎全中)。
#
# 只匹配"整段值就只有指示符"这一种形状:`description: >-foo` 不是合法 YAML,
# 按原文保留,不去猜(猜错了会把正常描述吃掉)。
_YAML_BLOCK_IND = re.compile(r"^[>|][-+]?[0-9]?$")

# 注入段标记。**只写前缀**,不带条数/括号后缀:条数会变(装一个技能就变),
# 标记是给 `split(mark)[0]` 用的,必须跨会话稳定,否则存盘剥离会漏掉这一刀。
SKILLS_MARK = "## 可用技能列表(Skills"

# ---- 预算默认值(与业界 Agent Skills 口径对齐;见 docs/skills-budget.md)----
# 单条描述上限,**按字符计**(不是字节)。业界 1024~1536 字符,取 1024。
# 旧名 SKILL_DESC_MAX 按**字节**计(汉字 3 字节 ⇒ 实际只有 66 字),已废弃但继续认。
_DESC_CHARS_DEFAULT = 1024
# 注入条数。业界建议每项目 5~8 个活跃技能;30 条会摊薄注意力。取 15(留余量)。
_MAX_INJECT_DEFAULT = 15
# 清单总预算 = 上下文窗口的 1%(业界口径)。窗口未知时按 1e6 兜底。
_BUDGET_FRAC = 0.01
_CTX_DEFAULT = 1000000

# 句子边界(截断优先切在这些字符**之后**)。硬切会产出 `…模拟器卡` 这种破损文本,
# 模型把它当噪声丢掉 —— 比"信息少一点"更坏。
_SENT_END = "。！？；.!?;"
_SENT_SOFT = "，,、)）】」"


def _clip_chars(s: str, maxc: int) -> str:
    """按**字符**截断(不是字节)。超长时保留**头 65% + ⋯ + 尾 35%**。

    两个刻意的设计(都来自实测,见 docs/skills-budget.md §1.2):
      · **必须留尾**:中文技能描述的触发词/边界通常在末尾("…时使用""不负责…")。
        纯头截等于系统性丢掉"什么时候该用我",13 个真实技能里 3 个因此失效
        (debugger 丢触发词、initializer 丢边界、yarn-… 丢掉答案本身)。
      · **优先句子边界**:在预算内往回找最近的 `。！？；.!?;`,找不到再找 `，,、`,
        最后才硬切。硬切产出的半句(`…报错、`)会被模型当噪声。
    """
    if maxc <= 0 or len(s) <= maxc:
        return s
    budget = maxc - 1                     # 给 `…` 留一格
    head_budget = int(budget * 0.65)
    tail_budget = budget - head_budget

    head = s[:head_budget]
    # 往回找句末;只在"至少保住 60% 头预算"时才采用(否则会为了一个句号砍掉大半内容)
    cut = -1
    for ch in _SENT_END:
        cut = max(cut, head.rfind(ch))
    if cut < head_budget * 0.6:
        soft = -1
        for ch in _SENT_SOFT:
            soft = max(soft, head.rfind(ch))
        cut = soft if soft >= head_budget * 0.6 else head_budget - 1
    head = head[:cut + 1]

    tail = s[-tail_budget:] if tail_budget > 0 else ""
    # 尾巴从头开始也要落在边界之后,否则起手就是半句
    for i, ch in enumerate(tail[:max(1, tail_budget // 3)]):
        if ch in _SENT_END or ch in _SENT_SOFT:
            tail = tail[i + 1:]
            break
    return (head + "\u2026" + tail).strip()


def _est_tokens(text: str) -> int:
    """粗估 token 数。用**真实 apilog 样本**标定的换算率 1 token ≈ 2.24 字节
    (1932 条 / 5.7 亿字节),这里取 2 字节/token 的保守侧 —— 宁可早降级,不要超预算。"""
    return max(1, len((text or "").encode("utf-8")) // 2)



def _strip(s: str) -> str:
    return s.strip(_WS)


def _squeeze(s: str) -> str:
    return _WS_RUN.sub(" ", s).strip(_WS)


def _read_lines(path: str):
    with open(path, "rb") as fh:
        text = fh.read().decode("utf-8", "replace")
    if text == "":
        return []
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]           # 末尾换行不产生额外一行(对齐 while read)
    return lines


def _parse_frontmatter(path: str):
    name = ""
    desc = ""
    in_front = False
    in_desc = False
    for line in _read_lines(path):
        if not in_front:
            if line == "---":
                in_front = True
            continue
        if line == "---":
            break
        if line.startswith("name:"):
            name = line[len("name:"):]
            in_desc = False
        elif line.startswith("description:"):
            desc = _strip(line[len("description:"):])
            # `description: >-` —— 指示符不是描述内容,摘掉,续行照旧往下拼。
            if _YAML_BLOCK_IND.match(desc):
                desc = ""
            in_desc = True
        elif in_desc and _INDENT.match(line):
            # 指示符也可能单独占一行(`description:` 换行写 `  >-`),同样摘掉。
            if not _strip(desc) and _YAML_BLOCK_IND.match(_strip(line)):
                continue
            desc = desc + " " + line
        else:
            in_desc = False
    return _strip(name), _squeeze(desc)


def _scan_entries(skills_dir: str, max_inject: str, desc_max: str, external: str):
    """扫出条目(未截断)。返回 [{name, desc, mtime, truncated}]。

    `desc_max` 按**字符**解释(P0 的 breaking 变更,见 docs/skills-budget.md §6.1)。
    `max_inject <= 0` 表示**不限条数**(修掉旧实现 `files[:n] if n > 0 else []` 的坑:
    设 0 会让所有技能静默消失)。真正兜底的是注入期的总预算。
    """
    external = str(external) == "1"
    try:
        n = int(max_inject)
    except (TypeError, ValueError):
        n = _MAX_INJECT_DEFAULT
    try:
        dmax = int(desc_max)
    except (TypeError, ValueError):
        dmax = _DESC_CHARS_DEFAULT
    files = [f for f in glob.glob(os.path.join(skills_dir, "*", "SKILL.md"))
             if os.path.isfile(f)]
    files.sort()                                        # 并列 mtime 的确定次序
    try:
        files.sort(key=os.path.getmtime, reverse=True)  # ls -t: mtime 降序(稳定)
    except OSError:
        pass
    if n > 0:
        files = files[:n]
    out = []
    for f in files:
        if external and (os.path.islink(f) or os.path.islink(os.path.dirname(f))):
            continue
        name, desc = _parse_frontmatter(f)
        if not name:
            name = os.path.basename(os.path.dirname(f))
        if not desc:
            continue
        try:
            mt = os.path.getmtime(f)
        except OSError:
            mt = 0.0
        out.append({"name": name, "desc": desc, "mtime": mt,
                    "truncated": (dmax > 0 and len(desc) > dmax)})
    return out


def scan_skills(skills_dir: str, max_inject: str, desc_max: str, external: str) -> str:
    """拼 `- 名: 描述` 清单(每行一条),按字符截断。**不管总预算**(那是 injection 的事)。"""
    try:
        dmax = int(desc_max)
    except (TypeError, ValueError):
        dmax = _DESC_CHARS_DEFAULT
    out = []
    for e in _scan_entries(skills_dir, max_inject, desc_max, external):
        out.append("- %s: %s\n" % (e["name"], _clip_chars(e["desc"], dmax)))
    return "".join(out)


def _budget_tokens() -> int:
    """清单总预算(业界口径:上下文窗口的 1%)。显式 env 覆盖优先。"""
    v = os.environ.get("SKILL_LIST_BUDGET_TOKENS", "")
    if v:
        try:
            return max(0, int(v))
        except ValueError:
            pass
    try:
        ctx = int(os.environ.get("CTX_WINDOW") or _CTX_DEFAULT)
    except (TypeError, ValueError):
        ctx = _CTX_DEFAULT
    return int(ctx * _BUDGET_FRAC)


def injection_report(skills_dir=None, max_inject=None, desc_max=None, external=None):
    """生成注入段 + **预算报告**。返回 dict:
        text      : 注入用文本(含标题与引导语;无技能时为空串)
        total     : 纳入清单的技能数
        degraded  : 因超预算被降级成"只给名字"的技能名列表
        dropped   : 连名字都放不下、被完全省略的技能名列表
        used      : 估算占用的 token
        budget    : 预算 token(0 = 不限)

    为什么要有这个函数(而不是让 injection 直接返回字符串):**超预算必须能被说出来**。
    静默地少注入一个技能 = 用户以为装了、其实永远不触发 —— 这正是本方案要消灭的失败模式。
    """
    if skills_dir is None:
        skills_dir = os.environ.get("SKILLS_DIR_DEFAULT") or os.path.join(
            os.environ.get("CT_HOME") or os.path.join(os.environ.get("HOME", ""), ".ct"),
            "skills")
    if max_inject is None:
        max_inject = os.environ.get("SKILL_MAX_INJECT", str(_MAX_INJECT_DEFAULT))
    if desc_max is None:
        # 新名优先;旧名 SKILL_DESC_MAX 仍认(单位语义已变,见 docs §6.1)
        desc_max = os.environ.get("SKILL_DESC_CHARS",
                                  os.environ.get("SKILL_DESC_MAX", str(_DESC_CHARS_DEFAULT)))
    if external is None:
        external = os.environ.get("SKILLS_DIR_EXTERNAL", "0")
    try:
        dmax = int(desc_max)
    except (TypeError, ValueError):
        dmax = _DESC_CHARS_DEFAULT

    entries = _scan_entries(skills_dir, max_inject, desc_max, external)
    budget = _budget_tokens()
    stats = _load_read_stats()          # 跨会话的 read_skill 统计(Q3(b) 的降级依据)
    counts = stats["counts"]
    # ⚠ **统计不足就不用它做排序**。这份统计是从本版才开始写的,**不包含历史使用**;
    # 拿一份空统计去判断"从没读过"= 把常用技能误降级。所以:
    #   数据不可信 → 退回 mtime 排序(等于 Q3(a)),报告中说明为什么
    #   数据可信   → 按"读过的保住描述,从没读过的先降"(Q3(b))
    trusted = _stats_trusted(stats["since"])
    stats_note = ""
    if not trusted:
        stats_note = ("技能使用统计自 %s 起才有记录,尚不足以判断哪些常用、哪些不用;"
                      "本次按最近修改优先排序"
                      % (time.strftime("%Y-%m-%d", time.localtime(stats["since"]))
                         if stats["since"] > 0 else "本次启动"))

    header = "%s,已列 %d 个)\n" % (SKILLS_MARK, len(entries))
    lead = "每行只是一句摘要,不是正文:匹配时先用 `read_skill` 读全文再按步骤执行。\n"
    # 固定开销:标题 + 引导语 + 每个名字行的外壳
    fixed = _est_tokens(header + lead)

    degraded, dropped, lines = [], [], []
    used = fixed
    if trusted:
        # Q3(b):读过的保住描述(已被证明有用),从没读过的先降;
        # 同档内按 mtime 降序(与注入顺序一致,保证会话内稳定 → 前缀缓存不抖)。
        order = sorted(range(len(entries)),
                       key=lambda i: (0 if counts.get(entries[i]["name"], 0) > 0 else 1,
                                      -entries[i]["mtime"]))
    else:
        order = sorted(range(len(entries)), key=lambda i: -entries[i]["mtime"])
    rank = {i: r for r, i in enumerate(order)}

    # ⚠ 必须按 `order` 遍历(而不是 entries 的原序):预算不够时,"先给谁"就是这里决定的。
    # 原实现算了 order/rank 却仍按原序遍历 —— 等于 (b) 从未生效(实测:读过 5 次的 debugger
    # 照样被降级)。这种"算了不用"的 bug 不会报错,只会让策略静默退化成 (a)。
    for i in order:
        e = entries[i]
        name = e["name"]
        full = "- %s: %s\n" % (name, _clip_chars(e["desc"], dmax))
        only = "- %s\n" % name
        if budget <= 0 or used + _est_tokens(full) <= budget:
            lines.append(full)
            used += _est_tokens(full)
        elif used + _est_tokens(only) <= budget:
            lines.append(only)
            used += _est_tokens(only)
            degraded.append(name)
        else:
            dropped.append(name)

    if not lines:
        if not entries:
            # 真的没有技能 → 空串(调用方据此不注入这一段)
            return {"text": "", "total": 0, "degraded": [], "dropped": [], "used": 0,
                    "budget": budget, "stats_trusted": trusted, "stats_note": stats_note}
        # ⚠ 有技能、但预算连"名字"都放不下。**绝不能返回空串** —— 那等于告诉用户
        # "你没有装技能",而事实是装了 N 个只是预算不够。这就是本方案要消灭的静默失败。
        # 宁可占几十个 token 也要把这件事说出来。
        allnames = [e["name"] for e in entries]
        msg = (header + lead +
               "(⚠ 清单预算不足:%d tokens 装不下任何技能,以下 %d 个**全部未列出**:%s;"
               "请精简技能或调大 SKILL_LIST_BUDGET_TOKENS)\n"
               % (budget, len(allnames), ", ".join(allnames)))
        return {"text": msg, "total": len(entries), "degraded": [], "dropped": allnames,
                "used": _est_tokens(msg), "budget": budget,
                "stats_trusted": trusted, "stats_note": stats_note}
    if degraded:
        lines.append("(以下 %d 个**只给了名字**、没有描述:需要时用 read_skill 试读 —— "
                     "它们的描述被预算挤掉了)\n" % len(degraded))
    if dropped:
        lines.append("(另有 %d 个技能因清单预算不足**未列出**;精简技能或调大 "
                     "SKILL_LIST_BUDGET_TOKENS)\n" % len(dropped))
    return {"text": header + lead + "".join(lines), "total": len(entries),
            "degraded": degraded, "dropped": dropped, "used": used, "budget": budget,
            "stats_trusted": trusted, "stats_note": stats_note}


def injection(skills_dir=None, max_inject=None, desc_max=None, external=None) -> str:
    """system 里那一段:**标题 + 一句"这是摘要不是正文" + 逐行清单**。没有技能返回空串。

    返回串**不带前导换行**(与 `scan_skills` 同形状,调用方自己拼 `"\\n\\n"`):
    两个调用点(单轮 `_system_prompt_text`、REPL 启动的 `seed_system(extra=…)`)
    各自的拼接约定不同,这里保持一个"裸块",别在函数里替它们决定间距。

    参数缺省从环境读 —— 环境变量与 `SKILLS_DIR_DEFAULT` 同源,不在 python 侧另抄配置。
    """
    return injection_report(skills_dir, max_inject, desc_max, external)["text"]



def cmd_injection(argv) -> int:
    skills_dir = argv[0] if len(argv) > 0 else ""
    max_inject = argv[1] if len(argv) > 1 else ""
    desc_max = argv[2] if len(argv) > 2 else ""
    external = argv[3] if len(argv) > 3 else "0"
    _contract.write_text(injection(skills_dir, max_inject, desc_max, external))
    return _contract.EXIT_OK


def cmd_scan(argv) -> int:
    skills_dir = argv[0] if len(argv) > 0 else ""
    max_inject = argv[1] if len(argv) > 1 else ""
    desc_max = argv[2] if len(argv) > 2 else ""
    external = argv[3] if len(argv) > 3 else "0"
    _contract.write_text(scan_skills(skills_dir, max_inject, desc_max, external))
    return _contract.EXIT_OK


def _truncate_by_lines(text: str, maxc: int) -> str:
    """复刻 awk 'acc += u8len($0)+1; if (acc>max) exit; print'(按**行**截,每行算字符数+1)。"""
    parts = text.split("\n")
    if parts and parts[-1] == "":
        parts = parts[:-1]
    acc = 0
    out = []
    for line in parts:
        acc += len(line) + 1
        if acc > maxc:
            break
        out.append(line)
    return "\n".join(out)


def _stats_path() -> str:
    """跨会话的 read_skill 统计文件。放 usage/ 下(与 apilog 同一处)。"""
    ct = os.environ.get("CT_HOME") or os.path.join(os.environ.get("HOME") or "", ".ct")
    return os.path.join(ct, "usage", "skill-reads.json")


def _load_read_stats() -> dict:
    """统计文件全文:{'since': 时间戳, 'counts': {技能名: 次数}}。缺失/坏文件返回空结构。

    ⚠ **为什么必须记 `since`**:这份统计是"从某个时刻起"才有的,**不包含**在那之前的历史。
    没有 since 就会把"统计刚开始"误当成"从没读过" —— 进而把一个其实常用的技能降级掉。
    这是本方案最容易犯的错,也是用户当面指出的(审计日志里那 23 条 read_skill 全是我开发时
    的命令,不是产品调用;真实使用史无从回溯)。
    """
    p = _stats_path()
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as fh:
            d = json.load(fh)
        if isinstance(d, dict) and isinstance(d.get("counts"), dict):
            return {"since": float(d.get("since") or 0),
                    "counts": {str(k): int(v) for k, v in d["counts"].items()
                               if isinstance(v, (int, float))}}
    except Exception:
        pass
    return {"since": 0.0, "counts": {}}


def read_counts() -> dict:
    """给 `/u` 与降级逻辑用的只读入口。"""
    return _load_read_stats()["counts"]


def read_stats_meta() -> dict:
    """/u 展示用:统计起点、整体是否已"可信"(样本够不够)。"""
    d = _load_read_stats()
    return {"since": d["since"], "counts": d["counts"],
            "trusted": _stats_trusted(d["since"])}


def _stats_trusted(since: float) -> bool:
    """统计是否已攒够、可以用来做"从没读过就不给描述"的判断。

    **不满足就退回 mtime 排序**(见 injection_report)——宁可保守,也不要凭一份刚生成的
    空统计把技能降级掉。门槛:
      · 统计文件存在且有起点时间;
      · 起点距今 ≥ SKILL_STATS_MIN_DAYS(默认 7 天)—— 一周内至少经历过若干次真实使用;
    可用 SKILL_STATS_TRUSTED=1 强制视为可信(测试/用户自己确认时用)。
    """
    if os.environ.get("SKILL_STATS_TRUSTED") in ("1", "true", "yes"):
        return True
    if since <= 0:
        return False
    try:
        days = float(os.environ.get("SKILL_STATS_MIN_DAYS", "7"))
    except ValueError:
        days = 7.0
    return (time.time() - since) >= days * 86400


def _record_read(name: str, skills_dir: str) -> None:
    """记一次"真的读了技能全文"。

    **只在读默认技能目录时记**:否则测试/临时目录里的 fixture 会把假名字写进真实统计
    (实测:py_skill_test 用的 alpha/leak 之类会污染)。统计是给"用户装了哪些、用过哪些"
    用的,只有默认目录有意义。

    绝不抛:记账坏了不该让读技能变慢或失败(与 apilog 同一条铁律)。
    """
    try:
        default = os.environ.get("SKILLS_DIR_DEFAULT") or os.path.join(
            os.environ.get("CT_HOME") or os.path.join(os.environ.get("HOME") or "", ".ct"),
            "skills")
        if os.path.realpath(skills_dir or "") != os.path.realpath(default):
            return
        d = _load_read_stats()
        if d["since"] <= 0:
            d["since"] = time.time()          # 第一次记账 = 统计起点(不可回溯,故必须记下)
        d["counts"][name] = d["counts"].get(name, 0) + 1
        p = _stats_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp.%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False, sort_keys=True)
        os.replace(tmp, p)          # 原子替换:半截文件会让下次读到坏 JSON
    except Exception:
        pass


def read_skill(name: str, skills_dir: str, read_max: str, external: str) -> dict:
    """读取技能全文(带 name 白名单 + 外置符号链接守卫)。返回 {content, status}。"""
    if not name:
        return {"content": "错误:技能名(name)不能为空", "status": ""}
    if "/" in name or ".." in name:
        return {"content": "错误:非法技能名: " + name,
                "status": " ⛔ 非法技能名:" + name}
    path = os.path.join(skills_dir, name, "SKILL.md")
    if str(external) == "1" and (os.path.islink(path)
                                 or os.path.islink(os.path.join(skills_dir, name))):
        return {"content": "错误:技能 %s 的目录或 SKILL.md 是符号链接,已拒绝读取"
                           "(外置技能目录里的链接可指向工作目录之外)" % name,
                "status": " ⛔ 技能为符号链接,已拒绝:" + name}
    if not os.path.isfile(path):
        return {"content": "错误:技能不存在: %s。可用技能见系统消息中的可用技能列表,"
                           "名称以列表中短横线后的名字为准。" % name,
                "status": " ⛔ 技能不存在:" + name}
    _record_read(name, skills_dir)
    with open(path, "rb") as fh:
        text = fh.read().decode("utf-8", "replace")
    try:
        rmax = int(read_max)
    except (TypeError, ValueError):
        rmax = 0
    # 把技能目录一起交回去:装进来的第三方技能常带脚本/模板(如
    # `scripts/render_xhs.py`),而模型的工作目录**不是**技能目录。以前这里只说
    # "这是 SKILL.md 全文",模型就按 `python scripts/x.py` 相对 CWD 去跑,必然找不到;
    # 报错看起来像"技能坏了",实际是少了一行路径。
    _where = "技能目录: %s(正文里的相对路径都相对于它,执行脚本请写绝对路径)\n\n" \
             % os.path.join(skills_dir, name)
    if len(text) > rmax:
        out = _truncate_by_lines(text, rmax)
        # ⚠ 这里刻意用**字面** `\n`(反斜杠+n),不是换行:复刻 bash 双引号串
        #   `"...:\n\n$out"` —— bash 双引号里 `\n` 是两个字符。原实现即如此(疑似历史
        #   笔误,应为 $'\n'),迁移只做等价、不改行为;要修另开一刀。
        content = "📖 技能 %s(SKILL.md,共 %d 字符,过长已截断):\\n\\n%s%s" % (
            name, len(text), _where, out)
    else:
        content = "📖 技能 %s(SKILL.md)全文:\\n\\n%s%s" % (name, _where, text.rstrip("\n"))
    return {"content": content, "status": " 已读取技能 %s" % name}


def cmd_read(argv) -> int:
    name = argv[0] if len(argv) > 0 else ""
    skills_dir = argv[1] if len(argv) > 1 else ""
    read_max = argv[2] if len(argv) > 2 else ""
    external = argv[3] if len(argv) > 3 else "0"
    out = read_skill(name, skills_dir, read_max, external)
    _contract.write_text(json.dumps(out, ensure_ascii=False) + "\n")
    return _contract.EXIT_OK


_COMMANDS = {
    "scan": cmd_scan,
    "injection": cmd_injection,
    "read": cmd_read,
}


def main(argv) -> int:
    if not argv or argv[0] not in _COMMANDS:
        sys.stderr.write(
            "skill: 未知子命令 %r(可用: %s)\n"
            % (argv[0] if argv else "", ", ".join(sorted(_COMMANDS)))
        )
        return _contract.EXIT_FAIL
    return _COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))