"""history —— 历史存档里的**纯 JSON 变换**(迁移自 wchat.sh 的 save_history/get_history)。

只摘"消息结构的变形"这两段,上屏/文件名清洗/全局赋值/文件 IO 全留 bash:
  · `strip_injected`    —— system 注入段(技能/记忆/auto/MCP)的统一剥离口。`pack`(bash
                            存盘路)与 `session.save_history`(Python 存盘路)共用它,
                            免得"两条存盘路各剥各的,其中一条忘了剥";
  · `pack`              —— 存盘前把 messages 包成存档对象,并**剥掉 system 里的注入段**
                           (技能/auto/MCP 清单不随历史存档,加载时重新注入最新列表);
  · `drop_orphan_tools` —— 加载时剔除"孤儿 tool"(前一条不是含其 tool_call_id 的
                           assistant),否则 API 400 且无输出。

退出码(见 `_contract`):
  0  成功,结果写 stdout
  1  未知子命令

用法:
  python3 -m wchat_py.history pack <model> <thinking> <mark> <mark2> <mark3>   # stdin=messages
  python3 -m wchat_py.history drop_orphan_tools                                # stdin=messages
"""

from __future__ import annotations

import json
import sys

from . import _contract


def strip_injected(msgs, marks):
    """就地剥掉 system 里从各标记起往后的注入段,返回同一个 list。

    口径与 bash `.[0].content | split($mark)[0]` 一致:每刀取**第一次出现之前**的部分
    (标记不在则原样)。给成注入顺序最直观,但顺序不影响结果 —— 先出现的标记会把
    它后面的整段(含后面的标记)一起切掉。

    为什么剥:`SKILLS_MARK`/`MEMORY_MARK` 段是**每次会话按当时的磁盘状态重建**的实时内容,
    跟着历史存档走只会在文件里留下一份过期副本。加载历史时 system 整体重建(见 repl 的
    "始终刷新 system"),所以剥掉不丢信息,只少让一份 1.6KB 的旧清单躺在每个存档里。
    """
    if msgs and isinstance(msgs[0], dict):
        c = msgs[0].get("content")
        if isinstance(c, str):
            for mk in marks or ():
                if mk:
                    c = c.split(mk)[0]
            msgs[0]["content"] = c.rstrip("\n")
    return msgs


def pack(messages_json: str, model: str, thinking: str,
         mark: str, mark2: str, mark3: str) -> str:
    """存盘对象:`{model, messages(已剥注入段), thinking:{type}, reasoning_effort, stream}`。

    剥离 = `.content | split($mark)[0] | split($mark2)[0] | split($mark3)[0]`:
    每刀取第一次出现**之前**的部分(标记不在则原样)。auto 注入段必须剥,否则下次普通模式
    加载这份历史,system 里还写着"当前处于 auto 模式"。
    """
    msgs = json.loads(messages_json)
    strip_injected(msgs, (mark, mark2, mark3))
    obj = {
        "model": model,
        "messages": msgs,
        "thinking": {"type": thinking},
        "reasoning_effort": "high",
        "stream": True,
    }
    return json.dumps(obj, ensure_ascii=False)


def drop_orphan_tools(messages_json: str):
    """清理工具消息配对,保证聊天历史可用于下一轮请求。

    旧实现只允许"紧挨着 assistant 的第一条 tool",于是一个 assistant 并行发起
    多个 tool_call(常见)时,第 2 个 tool 结果会被当孤儿删掉,反而留下不完整的
    tool_calls 让网关 400。这里按 assistant 声明的 call id 集合消费其后连续的
    tool 消息:
      · 所有匹配 id 的 tool 结果都保留(按 tool_calls 顺序);
      · 未被匹配的 tool 消息丢弃;
      · 某个 tool_call 没有结果时把它从 assistant.tool_calls 中移除(全部缺失时
        若 assistant 有正文则降级为普通 assistant,否则整条丢弃)。
    """
    try:
        msgs = json.loads(messages_json)
    except Exception:
        msgs = []
    if not isinstance(msgs, list):
        return []
    out = []
    i = 0
    n = len(msgs)
    while i < n:
        m = msgs[i]
        if not isinstance(m, dict):
            out.append(m)
            i += 1
            continue
        role = m.get("role")
        if role == "assistant":
            tcs = m.get("tool_calls")
            if isinstance(tcs, list):
                if not tcs:
                    m2 = dict(m)
                    m2.pop("tool_calls", None)
                    out.append(m2)
                    i += 1
                    continue
                call_ids = []
                call_tcs = []
                for tc in tcs:
                    if not isinstance(tc, dict):
                        continue
                    tid = tc.get("id")
                    if isinstance(tid, str) and tid:
                        call_ids.append(tid)
                        call_tcs.append(tc)
                j = i + 1
                got = {}
                while j < n and isinstance(msgs[j], dict) and msgs[j].get("role") == "tool":
                    tid = msgs[j].get("tool_call_id")
                    if tid in call_ids and tid not in got:
                        got[tid] = msgs[j]
                    j += 1
                kept = [tc for tc in call_tcs if tc.get("id") in got]
                if kept:
                    m2 = dict(m)
                    m2["tool_calls"] = kept
                    out.append(m2)
                    for tc in kept:
                        out.append(got[tc.get("id")])
                else:
                    c = m.get("content")
                    if c not in (None, ""):
                        m2 = dict(m)
                        m2.pop("tool_calls", None)
                        out.append(m2)
                i = j
                continue
        if role == "tool":
            # 没有紧邻在带 tool_calls 的 assistant 之后的 tool = 孤儿,丢弃
            i += 1
            continue
        out.append(m)
        i += 1
    return out


def cmd_pack(argv) -> int:
    model = argv[0] if len(argv) > 0 else ""
    thinking = argv[1] if len(argv) > 1 else ""
    mark = argv[2] if len(argv) > 2 else ""
    mark2 = argv[3] if len(argv) > 3 else ""
    mark3 = argv[4] if len(argv) > 4 else ""
    _contract.write_text(pack(_contract.read_stdin_text(), model, thinking, mark, mark2, mark3))
    return _contract.EXIT_OK


def cmd_drop_orphan_tools(argv) -> int:
    _contract.write_text(json.dumps(drop_orphan_tools(_contract.read_stdin_text()),
                                    ensure_ascii=False))
    return _contract.EXIT_OK


_COMMANDS = {
    "pack": cmd_pack,
    "drop_orphan_tools": cmd_drop_orphan_tools,
}


def main(argv) -> int:
    if not argv or argv[0] not in _COMMANDS:
        sys.stderr.write(
            "history: 未知子命令 %r(可用: %s)\n"
            % (argv[0] if argv else "", ", ".join(sorted(_COMMANDS)))
        )
        return _contract.EXIT_FAIL
    return _COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

