#!/usr/bin/env python3
"""模型主循环共用的小工具（cli.run_turn / session.orchestrate）。

只放无状态纯转换：避免两条 loop 各写一份导致行为漂移（历史上已出现
缺 id 处理、图片结果解析、输出截断不一致等问题）。
"""
import json
import os
import re


def wire_tool_calls(tcs):
    """把流式汇总的 tool_calls 规整为 assistant 消息里的 wire 结构。

    · 缺 id → 合成稳定 `call_<index>`（与随后 tool 结果的 id 对齐）；
    · 空 name → 占位 `__invalid_tool_call__`（不能让空 function name 进下一轮请求；
      执行侧仍按原 name 判断为空、不执行，并补配对的 error tool 结果）。
    """
    out = []
    for i, tc in enumerate(tcs or []):
        nm = str(tc.get("name") or "").strip() or "__invalid_tool_call__"
        cid = str(tc.get("id") or "").strip() or ("call_%d" % i)
        out.append({"id": cid, "type": "function",
                    "function": {"name": nm,
                                 "arguments": tc.get("arguments") or "{}"}})
    return out


def finish_warning(finish_reason):
    """把非正常结束原因转成可见告警；正常 stop/tool_calls 返回空串。"""
    fr = str(finish_reason or "")
    if fr == "content_filter":
        return "⚠ 模型输出被内容安全策略截断(finish_reason=content_filter)。"
    if fr in ("length", "max_tokens"):
        return ("⚠ 模型输出达到最大长度上限(finish_reason=%s),内容可能被截断;"
                "可回复「继续」让它接着写。" % fr)
    return ""


def tool_result_content(out, max_override=None):
    """工具返回值 → 进消息 content 的文本：IMGJSON 保留引用标记协议，其余统一截断。

    IMGJSON 分支必须先解析再处理（图片引用不能被文本截断破坏）；非 IMGJSON 文本统一
    走 _trunc_for_context，防止新增工具漏过上下文体积护栏。
    """
    from wchat_py.imgstate import imgjson_parts, with_markers
    from wchat_py.toolrun import _trunc_for_context
    if isinstance(out, str):
        img = imgjson_parts(out)
        if img:
            txt, refs = img
            return with_markers(txt, refs)
        return _trunc_for_context(out)
    return out


def compact_max_per_turn():
    """每个用户轮最多自动压缩次数（0/负值=不限制，默认 6）。"""
    try:
        v = int(os.environ.get("COMPACT_MAX_PER_TURN") or 6)
    except (TypeError, ValueError):
        v = 6
    return v


def estimate_request_tokens(msgs):
    """请求体粗估 token（messages + tools schema 字节 *2/5）。

    仅用于 overflow 兜底判据:tools schema 每请求都带,漏算会让 gate 附近漏判真越界。
    """
    import os as _os
    try:
        total = len(json.dumps(msgs, ensure_ascii=False).encode("utf-8"))
    except Exception:
        total = 0
    try:
        from wchat_py import tools as _tools
        tb = _tools.build(provider=_os.environ.get("WEB_SEARCH_PROVIDER", ""),
                          mcp_enable=(1 if _os.environ.get("MCP_ENABLE") == "1" else 0),
                          mcp_tools=None)
        raw = tb if isinstance(tb, str) else json.dumps(tb, ensure_ascii=False)
        total += len(raw.encode("utf-8"))
    except Exception:
        pass
    return total * 2 // 5


_IMGREF_MARK_RE = re.compile(r"\[\[IMGREF:[A-Za-z0-9_]+\]\]")


def _title_text(msg):
    """取一条消息里适合给标题模型看的正文：跳过工具消息/图片说明/引用标记。"""
    if not isinstance(msg, dict):
        return ""
    c = msg.get("content")
    if isinstance(c, list):
        c = "\n".join(p.get("text", "") for p in c
                       if isinstance(p, dict) and p.get("type") == "text")
    if not isinstance(c, str):
        return ""
    c = _IMGREF_MARK_RE.sub("", c)
    lines = []
    for ln in c.splitlines():
        s = ln.strip()
        if not s:
            continue
        if s.startswith("用户粘贴的图片:"):
            continue
        if s == "[图片已回收]":
            continue
        lines.append(ln)
    return "\n".join(lines).strip()


def title_messages(msgs):
    """把完整 messages 压成一次标题调用：只留 user/assistant 正文并截断。

    不能把完整历史（含 system 技能/记忆/MCP 清单、tool 结果、IMGREF 标记和图片
    caption）直接发给标题模型：既烧 token（apilog 审计 A1 会报“非主对话带大上下文”），
    也容易让标题被内部注入文本带偏。失败兜底由调用方负责。
    """
    parts = []
    for m in msgs or []:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        t = _title_text(m)
        if t:
            parts.append("%s: %s" % ("用户" if role == "user" else "助手", t))
    raw = "\n".join(parts)
    try:
        maxc = int(os.environ.get("TITLE_INPUT_MAX_CHARS") or 4000)
    except (TypeError, ValueError):
        maxc = 4000
    if maxc > 0 and len(raw) > maxc:
        head = min(600, maxc // 3)
        tail = max(0, maxc - head - 1)
        raw = raw[:head] + "…" + (raw[-tail:] if tail > 0 else "")
    instr = ("根据我们的聊天对话,总结一个恰当的标题。要求:标题简短精炼,"
             "不超过 30 字,不含特殊字符与换行;请通过调用 set_title 工具提交标题。")
    content = ("聊天对话记录:\n" + raw + "\n\n" + instr) if raw else instr
    return [{"role": "user", "content": content}]

def vision_unsupported(err):
    """错误文本是否属于“端点不支持图片输入”。"""
    try:
        from wchat_py import img as _img
        return bool(_img.reject_wording(err))
    except Exception:
        return False


def drop_images_for_vision():
    """端点拒绝图片时回收全部活图,返回回收张数(0 表示无需重试)。"""
    try:
        from wchat_py import imgstate as _ist
        items = list(_ist.live_items())
        for _fp, st in items:
            _ist.drop_ref(st.get("ref"), "vision-unsupported")
        return len(items)
    except Exception:
        return 0

