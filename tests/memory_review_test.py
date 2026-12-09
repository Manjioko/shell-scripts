#!/usr/bin/env python3
"""项目记忆改进闸门(docs/memory-review.md 的验收标准)。

钉四条**行为不变量**:
  A. **写入时去重** —— 同标题/近似标题不再堆积(真实库因此积了 5 份副本)
  B. **满载给出口** —— 超上限的报错必须附带"删谁"的建议,而不只是"请先合并"
  C. **索引行解析健壮** —— 标题里括号后面还有内容时不能整行解析失败
  D. **清理只动该动的** —— 不可达 topic 才移进 .trash/;重复组永远只列不删
"""
import json
import os
import shutil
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


W = tempfile.mkdtemp(prefix="memrev_")
os.environ["CT_HOME"] = os.path.join(W, "ct")
for k in ("MEMORY_LINES", "MEMORY_BYTES", "MEMORY_DIR",
          "MEMORY_DEDUP_JACCARD", "MEMORY_DEDUP_GROUP"):
    os.environ.pop(k, None)

from wchat_py import memory as M  # noqa: E402

# ─────────────────────────── A. 写入时去重
print("=== A. 写入去重 ===")
ck("A1 相似度:同一个坑的两种写法应 > 0.8",
   M.similarity("TUI-Ctrl-C-停不下前台命令-信号与取消标志双失效",
                "TUI-里-Ctrl-C-停不下前台命令-信号与取消标志双失效") > 0.8,
   "%.3f" % M.similarity("TUI-Ctrl-C-停不下前台命令-信号与取消标志双失效",
                         "TUI-里-Ctrl-C-停不下前台命令-信号与取消标志双失效"))
ck("A2 相似度:不相干的两条应 < 0.3",
   M.similarity("MCP 按 server 分座", "记忆索引预算满载") < 0.3)
ck("A3 相似度:空串不炸且为 0", M.similarity("", "x") == 0.0 and M.similarity("", "") == 0.0)

M.add("pitfall", "同一条坑", "现象/根因/做法")
ck("A4 首次写入成功", len(M.entries()) == 1, "%d" % len(M.entries()))
try:
    M.add("pitfall", "同一条坑", "现象/根因/做法")
    ck("A5 同标题第二次**必须被拦住**", False, "没拦住")
except M.MemoryError_ as e:
    ck("A5 同标题第二次被拦住", "已经有同一件事" in str(e), str(e)[:60])
ck("A6 拦住后索引仍是 1 条(没有堆积)", len(M.entries()) == 1, "%d" % len(M.entries()))
ck("A7 拦住后 topics 仍是 1 个", len(M.topics_list()) == 1, "%d" % len(M.topics_list()))

try:
    M.add("pitfall", "同一条坑位", "x")     # 只差一个字
    ck("A8 近似标题**必须被拦住**", False, "没拦住")
except M.MemoryError_ as e:
    ck("A8 近似标题被拦住并给出相似度", "很像" in str(e) and "相似度" in str(e), str(e)[:60])

M.add("fact", "完全不相干的另一件事", "x")
ck("A9 不相关的标题正常放行", len(M.entries()) == 2, "%d" % len(M.entries()))
# 带 topic= 的写入是"更新"语义,不该被拦
try:
    M.add("pitfall", "同一条坑", "更新后的详情", topic="同一条坑")
    ck("A10 带 topic= 的写入视为更新,不被拦", True)
except M.MemoryError_:
    ck("A10 带 topic= 的写入视为更新,不被拦", False, "被拦住了")
ck("A11 阈值可配:", os.environ.get("MEMORY_DEDUP_JACCARD") is None)
os.environ["MEMORY_DEDUP_JACCARD"] = "0.99"
ck("A12 阈值调高后近似不再拦(可配生效)",
   (lambda: (M.find_duplicate("同一条坑位X")[0] != "near"))(), "")

# ─────────────────────────── B. 满载给出口
print("=== B. 满载时给淘汰建议 ===")
W2 = tempfile.mkdtemp(prefix="memrev2_")
os.environ["CT_HOME"] = W2
os.environ["MEMORY_LINES"] = "3"
_raised = ""
try:
    for t in ("闸门跑六分钟要放后台", "yarn 证书过期换镜像",
              "硬墙 H6 拦凭据路径", "MCP daemon 会成孤儿"):
        M.add("fact", t, "x")
except M.MemoryError_ as e:
    _raised = str(e)
ck("B1 超上限确实报错", "超过上限" in _raised, _raised[:60])
ck("B2 报错里附带**具体淘汰候选**", "建议淘汰对象" in _raised, _raised[:200])
ck("B3 候选里带原因(不是只有标题)", "从未被读过" in _raised or "重复" in _raised or "最旧" in _raised)
ck("B4 候选里给出可省字节数", "省 " in _raised and "B" in _raised)
ck("B5 给出可操作出口(rewrite / prune)", "rewrite" in _raised or "prune" in _raised)
os.environ.pop("MEMORY_LINES", None)

# ─────────────────────────── C. 解析健壮
print("=== C. 索引行解析 ===")
for line, ek, et, etp in [
    ("- [pitfall] 甲(乙);丙", "pitfall", "甲(乙);丙", ""),
    ("- [pitfall] 甲(乙)", "pitfall", "甲", "乙"),
    ("- [fact] 甲", "fact", "甲", ""),
    ("- [pitfall] 惰性化后\"None\"漂移(无限重启);哨兵值换三态状态机",
     "pitfall", "惰性化后\"None\"漂移(无限重启);哨兵值换三态状态机", ""),
]:
    r = M.parse_index(line)[0]
    ck("C 解析 %r" % line[:34], r["kind"] == ek and r["title"] == et and r["topic"] == etp,
       "got kind=%r title=%r topic=%r" % (r["kind"], r["title"], r["topic"]))
ck("C 无法解析的行仍走 raw 旁路(不丢)",
   M.parse_index("随便一行没格式")[0]["raw"] == "随便一行没格式")

# ─────────────────────────── D. 清理只动该动的
print("=== D. 清理:只移不可达,重复组只列 ===")
W3 = tempfile.mkdtemp(prefix="memrev3_")
os.environ["CT_HOME"] = W3
os.environ.pop("MEMORY_LINES", None)
M.add("fact", "会被索引引用的条目", "详情")
M.add("fact", "另一条被引用的", "详情")
# 手工造两个"不可达"topic 文件(索引里没有它们)
td = M.topics_dir()
for nm in ("孤儿甲.md", "孤儿乙.md"):
    open(os.path.join(td, nm), "w", encoding="utf-8").write(
        "---\ntype: fact\nmodified: 2026-01-01T00:00:00\ntitle: %s\n---\n\nx\n" % nm[:-3])
plan = M.cleanup_plan()
ck("D1 计划里列出不可达 topic", len(plan["unreachable"]) >= 2, repr(plan["unreachable"]))
ck("D2 可达的不被误判为不可达", "会被索引引用的条目" not in plan["unreachable"])
ck("D3 dry-run 不动文件",
   all(os.path.isfile(os.path.join(td, n + ".md")) for n in plan["unreachable"]))
moved = M.cleanup_apply(plan, apply=True)
ck("D4 --apply 移走不可达的", len(moved) >= 2, repr(moved))
ck("D5 移进 .trash/ 而非直删(可恢复)",
   all(os.path.isfile(os.path.join(td, ".trash", n + ".md")) for n in moved))
ck("D6 原位置已不存在", not any(os.path.isfile(os.path.join(td, n + ".md")) for n in moved))
ck("D7 可达的 topic 仍在", os.path.isfile(os.path.join(td, "会被索引引用的条目.md")))
# 重复组只列不删
plan2 = M.cleanup_plan()
ck("D8 重复组在计划里单列", "dup_groups" in plan2 and isinstance(plan2["dup_groups"], list))
_moved2 = M.cleanup_apply(plan2, apply=True)
ck("D9 --apply 绝不动重复组(只列不删)", _moved2 == [], repr(_moved2))

# ─────────────────────────── E. 记账
print("=== E. read 记账(淘汰建议的依据) ===")
os.environ["CT_HOME"] = W3
_before = M._read_counts()
M.tool_run({"action": "read", "topic": "会被索引引用的条目"})
_after = M._read_counts()
ck("E1 读了详情会记账", _after.get("会被索引引用的条目", 0) == _before.get(
    "会被索引引用的条目", 0) + 1, repr(_after))
ck("E2 没有统计时不假装知道(空 dict)", isinstance(_before, dict))

print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
shutil.rmtree(W, ignore_errors=True)
shutil.rmtree(W2, ignore_errors=True)
shutil.rmtree(W3, ignore_errors=True)
sys.exit(0 if F == 0 else 1)

