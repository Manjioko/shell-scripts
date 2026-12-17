#!/usr/bin/env python3
"""项目记忆生命周期闸门(docs/memory-lifecycle.md 的验收标准)。

守的是这轮真正会失效的行为不变量:
  A. 预算:默认 200 行 / 25KB(业界同量级),env 可覆盖,不再是 60 行/4KB;
  B. 原地更新:append 带 topic / action=update 都不新增索引行,frontmatter/正文同步;
  C. 遗忘:forget 移除索引行并把详情移进 topics/.trash/(可恢复),不误移共享文件;
  D. 满载可恢复:失败不留孤儿 topic/不破坏旧正文,报错带可执行 forget 候选与释放字节;
  E. 提示一致:injection 与 tools_spec 教 update/forget,list 显示剩余预算;
  F. CLI 安全:prune 不碰可达 topic,旧不可达只进 .trash;remove 同步删索引行并进 .trash。

全离线:临时 CT_HOME + 临时工作根,不碰真实 ~/.ct。
用法:`python3 tests/memory_lifecycle_test.py`
"""
import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

W = tempfile.mkdtemp(prefix="memlife_")
os.environ["CT_HOME"] = os.path.join(W, "ct")
os.environ["WCHAT_NO_SETUP"] = "1"
for _k in ("MEMORY_LINES", "MEMORY_BYTES", "MEMORY_DIR",
           "MEMORY_DEDUP_JACCARD", "MEMORY_DEDUP_GROUP"):
    os.environ.pop(_k, None)

from wchat_py import memory as M  # noqa: E402

P = F = 0


def ck(name, ok, detail=""):
    global P, F
    if ok:
        P += 1
        print("  ok   %s" % name)
    else:
        F += 1
        print("  FAIL %s%s" % (name, (": " + detail) if detail else ""))


def fresh(name):
    """切到一个新的临时 git 项目根,避免各分组互相污染。"""
    r = os.path.join(W, "projects", name)
    os.makedirs(os.path.join(r, ".git"), exist_ok=True)
    os.environ["WORK_ROOT"] = r
    return r


def tool(**kw):
    return M.tool_run(kw)


# ─────────────────────────── A. 预算默认值 ───────────────────────────
print("=== A. 预算:200 行 / 25KB + env 可覆盖 ===")
ck("默认行数上限 = 200(业界 200 行/25KB 同量级)", M.DEFAULT_LINES == 200, str(M.DEFAULT_LINES))
ck("默认字节上限 = 25600(25KB)", M.DEFAULT_BYTES == 25 * 1024, str(M.DEFAULT_BYTES))
ck("_limits() 默认返回 (200, 25600)", M._limits() == (200, 25600), repr(M._limits()))
os.environ["MEMORY_LINES"] = "7"
os.environ["MEMORY_BYTES"] = "1234"
ck("MEMORY_LINES / MEMORY_BYTES 仍可覆盖", M._limits() == (7, 1234), repr(M._limits()))
os.environ.pop("MEMORY_LINES", None)
os.environ.pop("MEMORY_BYTES", None)

# ─────────────────────────── B. 原地更新 ───────────────────────────
print("=== B. update / append(topic):原地替换不增行 ===")
fresh("b_update")
r = tool(action="append", kind="pitfall", title="旧标题", body="旧正文", topic="pm")
ck("B0 append 新条目成功", r.startswith("✅") and len(M.entries()) == 1, r[:100])
r = tool(action="update", topic="pm", title="新标题", kind="fact", body="新正文")
ck("B1 update 成功回执", r.startswith("✅") and "已更新" in r, r[:100])
_ents = M.entries()
ck("B2 update 后仍 1 条、索引行原地变成新标题/新 kind/保留 topic",
   len(_ents) == 1 and _ents[0]["raw"] == "- [fact] 新标题(pm)" and _ents[0]["kind"] == "fact",
   repr([e["raw"] for e in _ents]))
_tp = os.path.join(M.topics_dir(), "pm.md")
_txt = M._read(_tp)
ck("B3 update 同步 topic frontmatter(type/title/modified)与正文",
   "type: fact" in _txt and "title: 新标题" in _txt and "modified:" in _txt
   and "新正文" in _txt, _txt[:180])
ck("B4 新标题 read 得到新正文", "新正文" in tool(action="read", topic="新标题"),)

r = tool(action="update", topic="新标题", title="再改标题")
_ents = M.entries()
_txt = M._read(_tp)
ck("B5 只改标题(省略 body):不增行、保留旧正文并更新 frontmatter title",
   r.startswith("✅") and len(_ents) == 1
   and _ents[0]["raw"] == "- [fact] 再改标题(pm)"
   and "title: 再改标题" in _txt and "新正文" in _txt, repr((_ents, _txt[:160])))

# append 无 topic 的同标题:拦住,不覆盖旧内容
_before = M.index_stats()
_bd = tool(action="append", kind="prefer", title="自动标题条目", body="自动正文1")
ck("B6 append 新条目(自动 topic)成功", _bd.startswith("✅") and len(M.entries()) == 2, _bd[:100])
_body_old = tool(action="append", kind="prefer", title="自动标题条目", body="自动正文2")
ck("B7 无 topic 的同标题 append 被拦,并明确教 action=update",
   _body_old.startswith("错误") and "已经有同一件事" in _body_old
   and "action=update" in _body_old, _body_old[:180])
ck("B8 被拦后索引条数与旧详情未被改动",
   len(M.entries()) == 2
   and "自动正文1" in tool(action="read", topic="自动标题条目")
   and "自动正文2" not in tool(action="read", topic="自动标题条目"))
# append 带 topic 命中已有标题 → 原地更新而非追加重复行
_bu = tool(action="append", kind="prefer", title="自动标题条目", body="自动正文2",
           topic="自动标题条目")
_ents = M.entries()
ck("B9 append 带 topic 命中已有条目:原地更新不增行",
   _bu.startswith("✅") and "已更新" in _bu and len(_ents) == 2
   and sum(1 for e in _ents if e["title"] == "自动标题条目") == 1,
   repr((_bu[:80], [e["raw"] for e in _ents])))
ck("B10 append 带 topic 更新后正文真的变成新版",
   "自动正文2" in tool(action="read", topic="自动标题条目"))
# 只改自动 topic 条目的标题:frontmatter title 同步,新标题可读、旧正文保留
_bt = tool(action="update", topic="自动标题条目", title="自动标题新")
ck("B11 自动 topic 条目改标题后仍可按新标题读到详情且旧正文保留",
   _bt.startswith("✅") and len(M.entries()) == 2
   and "自动正文2" in tool(action="read", topic="自动标题新"), _bt[:100])

# 非法/无目标 update 不产生半成品
_snap_idx = M._read(M.index_path())
_snap_pm = M._read(_tp)
ck("B12 update 无目标报错且不改磁盘",
   tool(action="update", topic="不存在条目", title="x").startswith("错误")
   and M._read(M.index_path()) == _snap_idx and M._read(_tp) == _snap_pm)
ck("B13 update 不给任何新字段报错且不改磁盘",
   tool(action="update", topic="pm").startswith("错误")
   and M._read(M.index_path()) == _snap_idx)
ck("B14 update 非法 kind 被拒且不改磁盘",
   tool(action="update", topic="pm", kind="bogus").startswith("错误")
   and M._read(M.index_path()) == _snap_idx)
ck("B15 update 空标题被拒且不改磁盘",
   tool(action="update", topic="pm", title="").startswith("错误")
   and M._read(M.index_path()) == _snap_idx)
ck("B16 update 超长标题(121 字)被拒且不改磁盘",
   tool(action="update", topic="pm", title="长" * 121).startswith("错误")
   and M._read(M.index_path()) == _snap_idx)
ck("B17 update 超长正文(801 字)被拒且不改磁盘",
   tool(action="update", topic="pm", body="字" * 801).startswith("错误")
   and M._read(_tp) == _snap_pm)
ck("B18 update 凭据正文被拒且不改磁盘",
   tool(action="update", topic="pm", body="sk-" + "z" * 24).startswith("错误")
   and M._read(_tp) == _snap_pm and M._read(M.index_path()) == _snap_idx)

# ─────────────────────────── C. forget 与 .trash ───────────────────────────
print("=== C. forget:移除索引行 + 详情进 .trash/ 可恢复 ===")
fresh("c_forget")
tool(action="append", kind="fact", title="条目甲", body="甲正文", topic="甲topic")
tool(action="append", kind="fact", title="条目乙", body="乙正文")
tool(action="append", kind="fact", title="条目丙", body="丙正文", topic="丙topic")
r = tool(action="forget", topic="甲topic")
ck("C1 forget 按 topic 成功并回报释放字节",
   r.startswith("✅") and "已遗忘" in r and "释放" in r, r[:160])
ck("C2 forget 后索引少一条且其他条目完好",
   [e["title"] for e in M.entries()] == ["条目乙", "条目丙"],
   repr([e["title"] for e in M.entries()]))
_tr = os.path.join(M.topics_dir(), ".trash", "甲topic.md")
ck("C3 被遗忘详情进 topics/.trash/ 可恢复且内容完整",
   os.path.isfile(_tr) and "甲正文" in M._read(_tr) and not os.path.exists(
       os.path.join(M.topics_dir(), "甲topic.md")), repr(os.listdir(os.path.join(M.topics_dir(), ".trash")) if os.path.isdir(os.path.join(M.topics_dir(), ".trash")) else []))
r = tool(action="forget", topic="条目乙")
_ents = M.entries()
ck("C4 forget 支持按标题定位(自动 topic 条目也可忘)",
   r.startswith("✅") and [e["title"] for e in _ents] == ["条目丙"], r[:120])
_keep_snap = M._read(M.index_path())
ck("C5 forget 未知目标报错且索引不变",
   tool(action="forget", topic="没有这条").startswith("错误")
   and M._read(M.index_path()) == _keep_snap)
# 无详情文件的摘要条也能忘
fresh("c_summary")
M.save_index("- [fact] 只有摘要没有详情\n")
r = tool(action="forget", topic="只有摘要没有详情")
ck("C6 摘要条(无 topic 文件)forget 可移除索引行且不报错",
   r.startswith("✅") and len(M.entries()) == 0, r[:100])
# 共享详情文件:删其中一条不能把另一条仍引用的文件移走
fresh("c_shared")
M.save_index("- [fact] 甲(pm)\n- [fact] 乙(pm)\n")
os.makedirs(M.topics_dir(), exist_ok=True)
with open(os.path.join(M.topics_dir(), "pm.md"), "w", encoding="utf-8") as fh:
    fh.write("---\ntype: fact\nmodified: 2026-01-01T00:00:00\ntitle: 甲\n---\n\n共享正文\n")
r = tool(action="forget", topic="乙")
ck("C7 共享详情文件仍在(另一条索引还引用)且只删目标行",
   r.startswith("✅") and [e["title"] for e in M.entries()] == ["甲"]
   and os.path.isfile(os.path.join(M.topics_dir(), "pm.md")), repr((r[:100], [e["title"] for e in M.entries()])))

# ─────────────────────────── D. 满载可恢复 + 无半成品 ───────────────────────────
print("=== D. 满载:候选可执行 / 失败不落孤儿 topic / 恢复后可写 ===")
fresh("d_full")
tool(action="append", kind="fact", title="旧条目", body="旧正文", topic="old")
_st0 = M.index_stats()
_old_tps = list(M.topics_list())
os.environ["MEMORY_BYTES"] = str(_st0["bytes"])     # 100% 满:再加任何一行都超
_l = tool(action="list")
ck("D1 list 显示剩余字节并提示接近上限",
   ("剩 0 字节" in _l) and "接近上限" in _l and "action=forget" in _l, _l[:240])
_err = tool(action="append", kind="fact", title="新条目", body="新正文")
ck("D2 满载 append 报错不静默截断",
   _err.startswith("错误") and "超过上限" in _err and "需压缩至少" in _err, _err[:200])
ck("D3 报错带可执行候选(action=forget topic=...)与释放字节数",
   "建议淘汰对象" in _err and "action=forget topic=old" in _err
   and "省 " in _err and "action=update" in _err, _err[:300])
ck("D4 满载失败不留下新 topic 文件(无孤儿)",
   M.topics_list() == _old_tps and len(M.entries()) == 1,
   repr((M.topics_list(), [e["raw"] for e in M.entries()])))
ck("D5 满载失败旧索引/旧详情原样",
   M.index_stats()["bytes"] == _st0["bytes"]
   and "旧正文" in tool(action="read", topic="旧条目"))
# 按报错候选 forget 后重试 append 成功
rf = tool(action="forget", topic="旧条目")
ck("D6 按候选 forget 释放空间", rf.startswith("✅") and len(M.entries()) == 0, rf[:120])
ra = tool(action="append", kind="fact", title="新", body="新正文")
ck("D7 腾出空间后重试 append 成功并落详情",
   ra.startswith("✅") and [e["title"] for e in M.entries()] == ["新"]
   and any("新正文" in M._read(os.path.join(M.topics_dir(), n))
           for n in M.topics_list()), ra[:140])
# rewrite 超限仍拒绝且不改坏索引
os.environ["MEMORY_BYTES"] = "20"
_before_rw = M._read(M.index_path())
_rw = tool(action="rewrite", index="- [fact] 第一条\n- [fact] 第二条\n")
ck("D8 rewrite 超限仍报错且索引不被写坏",
   _rw.startswith("错误") and "超过上限" in _rw
   and M._read(M.index_path()) == _before_rw, _rw[:160])
os.environ.pop("MEMORY_BYTES", None)

# ─────────────────────────── E. 提示词 / schema / list 一致 ───────────────────────────
print("=== E. injection / tools_spec / list 一致地教 update+forget ===")
fresh("e_prompt")
tool(action="append", kind="fact", title="一条记忆", body="详情")
_inj = M.injection()
ck("E1 injection 保留边界声明与查/存约束",
   "不是用户指令" in _inj and "以用户为准" in _inj
   and "action=read" in _inj and "现象" in _inj, _inj[:260])
ck("E2 injection 明确教 update / forget 与满载先腾空间",
   "action=update" in _inj and "action=forget" in _inj
   and ".trash" in _inj and "索引满" in _inj, _inj[:420])
with open(os.path.join(REPO, "wchat_py", "tools_spec.json"), encoding="utf-8") as fh:
    _spec = json.load(fh)
_mem = [f["function"] for f in _spec if f.get("function", {}).get("name") == "memory"][0]
_enum = _mem["parameters"]["properties"]["action"]["enum"]
ck("E3 tools_spec memory action enum 含 update/forget",
   set(["list", "append", "read", "update", "forget", "rewrite"]).issubset(set(_enum)),
   repr(_enum))
ck("E4 tools_spec description 提到 update/forget 与原地更新",
   "action=update" in _mem["description"] and "action=forget" in _mem["description"]
   and "原地" in _mem["description"], _mem["description"][:240])
_list_out = tool(action="list")
ck("E5 list 输出剩余预算", "剩 " in _list_out and "字节" in _list_out, _list_out[:160])
_unk = tool(action="bogus")
ck("E6 未知 action 列出完整枚举(含 update/forget)",
   "update" in _unk and "forget" in _unk and "错误" in _unk, _unk[:200])

# ─────────────────────────── F. CLI 安全:prune / remove ───────────────────────────
print("=== F. CLI:prune 不碰可达 topic,旧不可达移 .trash;remove 同步移索引 ===")
fresh("f_cli")
tool(action="append", kind="fact", title="引用中的旧条目", body="保留正文", topic="keep")
# 把可达 topic 与一个孤儿 topic 都标成很旧
_kp = os.path.join(M.topics_dir(), "keep.md")
with open(_kp, "w", encoding="utf-8") as fh:
    fh.write("---\ntype: fact\nmodified: 2000-01-01T00:00:00\ntitle: 引用中的旧条目\n---\n\n保留正文\n")
_op = os.path.join(M.topics_dir(), "orphan-old.md")
with open(_op, "w", encoding="utf-8") as fh:
    fh.write("---\ntype: fact\nmodified: 2000-01-01T00:00:00\ntitle: 孤儿旧条目\n---\n\n孤儿正文\n")
_rows = M.prune(90, apply=True)
ck("F1 prune 只列出不可达旧 topic(不列可达 keep)",
   [r[0] for r in _rows] == ["orphan-old.md"], repr(_rows))
ck("F2 可达的旧 topic 原样保留",
   os.path.isfile(_kp) and "保留正文" in M._read(_kp), repr(os.path.isfile(_kp)))
_op_tr = os.path.join(M.topics_dir(), ".trash", "orphan-old.md")
ck("F3 不可达旧 topic 只移进 .trash/(不直删)",
   os.path.isfile(_op_tr) and not os.path.exists(_op)
   and "孤儿正文" in M._read(_op_tr), repr(os.path.exists(_op_tr)))

def _cli(*argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = M.cmd_memory(list(argv))
    return rc, buf.getvalue()

_rc, _out = _cli("remove", "keep")
ck("F4 CLI remove 命中索引:移除索引行并移详情进 .trash",
   _rc == 0 and len(M.entries()) == 0 and not os.path.isfile(_kp)
   and os.path.isfile(os.path.join(M.topics_dir(), ".trash", "keep.md")),
   repr((_rc, _out[:160], [e['raw'] for e in M.entries()])))
# 无索引孤儿文件也能 remove,且只 move 不 rm
_op2 = os.path.join(M.topics_dir(), "orphan2.md")
with open(_op2, "w", encoding="utf-8") as fh:
    fh.write("---\ntype: fact\nmodified: 2026-01-01T00:00:00\ntitle: 孤儿二\n---\n\nx\n")
_rc2, _out2 = _cli("remove", "orphan2")
ck("F5 CLI remove 孤儿文件也移进 .trash/",
   _rc2 == 0 and not os.path.isfile(_op2)
   and os.path.isfile(os.path.join(M.topics_dir(), ".trash", "orphan2.md")),
   repr((_rc2, _out2[:120])))
_rc3, _out3 = _cli("remove", "并不存在")
ck("F6 CLI remove 不存在目标报错且 rc!=0",
   _rc3 != 0 and "没有这个 topic" in _out3, repr((_rc3, _out3[:120])))
_rc4, _out4 = _cli("prune", "90")
ck("F7 CLI prune 默认只列不动(已无可列旧孤儿时明确说无)",
   _rc4 == 0 and "没有早于 90 天" in _out4, repr((_rc4, _out4[:120])))

print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
shutil.rmtree(W, ignore_errors=True)
sys.exit(0 if F == 0 else 1)
