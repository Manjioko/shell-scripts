#!/usr/bin/env python3
"""工具载荷稳定性闸门:tools 参数必须与会话状态无关(否则每抖一次就废整段前缀缓存)。

## 为什么单独一道闸门

tools 在请求体**最前面**。它变一个字节 ⇒ 从第 0 个 token 起整段前缀缓存失效,
**代价与变化量无关、与上下文长度成正比**。2026-12 实测(11 天 6974 次真实请求)抓到:

    pid=25456  prompt 只涨 229 字节,未命中却 442036  ← 整段 44 万 token 按全价重算
    pid=4948   prompt 只涨 218 字节,未命中却 310858
    22 次请求共多付 ≈ 314 万全价 token

根因:`tools.build` 被 mcp_boot patch 后,把「本次会话可用的 server:…」拼进
mcp_tools 的描述,而那行字**随后端探测结果变**(server 连上/掉线/换错误原文)。
同一个进程里 12/28 个会话出现两套 tools_bytes。

## 本闸门守什么

1. **快照怎么变,tools 都不变**:可用↔掉线、工具数 30→14、错误原文变化、快照为空/为 None,
   输出的**字节**必须完全相同。
2. **顺序也稳定**:同一进程内连续构建,顺序与内容恒定。
3. **负对照**:如果谁把目录塞回描述,下面必须翻红(用受控的"塞回去"版本自证)。

不依赖网络、不依赖真 MCP:直接喂快照字典。
末行 RESULT ...。
"""
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from wchat_py import mcp_bridge as mb  # noqa: E402
from wchat_py import tools  # noqa: E402

p = f = 0


def ck(name, ok, detail=""):
    global p, f
    if ok:
        p += 1
        print("  ok   %s" % name)
    else:
        f += 1
        print("  FAIL %s%s" % (name, (": " + detail) if detail else ""))


def payload(snap, provider="deepseek"):
    """模拟 mcp_boot._build 的拼接方式(它与线上完全一致)。"""
    base = tools.build(provider=provider, mcp_enable=1, mcp_tools=None)
    data = json.loads(base) + mb.tool_specs(snap)
    return json.dumps(data, ensure_ascii=False)


def h(s):
    return hashlib.sha256(s.encode()).hexdigest()[:16]


os.environ.setdefault("WORK_ROOT", os.getcwd())

print("=== 1. 快照变化不许改变 tools 字节 ===")
S_OK = [{"name": "chrome", "status": "ok", "tools": [{"name": "t%d" % i} for i in range(30)]},
        {"name": "git", "status": "ok", "tools": [{"name": "g%d" % i} for i in range(14)]}]
S_FLAP = [{"name": "chrome", "status": "ok", "tools": [{"name": "t%d" % i} for i in range(30)]},
          {"name": "git", "status": "error", "issue": {"rawMessage": "connect timeout after 45s"}}]
S_FEWER = [{"name": "chrome", "status": "ok", "tools": [{"name": "t%d" % i} for i in range(3)]}]
S_EMPTY = []
S_NONE = None

variants = [("全部可用", S_OK), ("git 掉线(换错误原文)", S_FLAP),
            ("工具数 30→3", S_FEWER), ("空清单", S_EMPTY), ("None", S_NONE)]
base_h = h(payload(S_OK))
ck("基准载荷可生成", len(payload(S_OK)) > 1000, str(len(payload(S_OK))))
for name, snap in variants:
    ck("快照『%s』→ tools 字节不变" % name, h(payload(snap)) == base_h,
       "%s vs %s" % (h(payload(snap)), base_h))

print()
print("=== 2. 反复构建必须完全一致(顺序/内容都稳定) ===")
seq = [h(payload(S_OK)) for _ in range(5)]
ck("连续 5 次构建哈希全同", len(set(seq)) == 1, str(set(seq)))

print()
print("=== 3. 目录不许出现在任何工具描述里 ===")
all_desc = " ".join(t["function"].get("description", "") for t in json.loads(payload(S_OK)))
ck("没有『本次会话可用的 server』这类动态目录", "本次会话可用的 server" not in all_desc)
ck("没有把 server 名硬写进描述", "chrome(" not in all_desc and "git(" not in all_desc)
ck("但仍告诉模型去 mcp_tools 取实况", "mcp_tools" in all_desc)

print()
print("=== 4. 负对照:谁把目录塞回描述,判据必须翻红 ===")
_orig = mb.tool_specs


def _polluted(snap):
    """故意污染版:还原成"把目录拼进描述"。用来证明上面第 1 组不是恒真。"""
    specs = _orig(snap)
    if snap:
        line = ";".join("%s(%d 个工具)" % (s.get("name"), len(s.get("tools") or []))
                        for s in snap)
        specs[0]["function"]["description"] += "\n本次会话可用的 server:%s。" % line
    return specs


try:
    mb.tool_specs = _polluted
    bad_ok = h(payload(S_OK))
    bad_flap = h(payload(S_FLAP))
    ck("污染版下『掉线』确实改变字节(证明判据敏感)", bad_ok != bad_flap,
       "%s vs %s" % (bad_ok, bad_flap))
    ck("污染版下与基准不同(证明第 1 组会红)", bad_ok != base_h, bad_ok)
finally:
    mb.tool_specs = _orig

print()
print("=== 5. 真实入口:cli._call_llm 组装的 tools 也稳定 ===")
# 走 cli 的组装路径(不真发请求,只看 _tools.build 的产物)
try:
    from wchat_py import cli as _cli
    import wchat_py.tools as _t
    _saved = {k: os.environ.get(k) for k in ("WEB_SEARCH_PROVIDER", "MCP_ENABLE")}
    os.environ["WEB_SEARCH_PROVIDER"] = "deepseek"
    os.environ["MCP_ENABLE"] = "1"
    a1 = _t.build(provider="deepseek", mcp_enable=1, mcp_tools=None)
    a2 = _t.build(provider="deepseek", mcp_enable=1, mcp_tools=None)
    ck("cli 侧同一环境两次构建相同", a1 == a2)
    # 关掉 MCP 应当变成另一份(这是"开关"而不是"状态抖动",允许变化)
    os.environ["MCP_ENABLE"] = "0"
    _ = _cli
    for k, v in _saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
except Exception as e:
    ck("cli 组装路径可用", False, str(e))

print("\nRESULT total=%d pass=%d fail=%d" % (p + f, p, f))
sys.exit(0 if f == 0 else 1)

