#!/usr/bin/env python3
"""subtitle —— 音频转字幕的纯逻辑(方案见 docs/subtitle-tool.md)。

分句/断条、词级→字符级时间轴、已知字数比例对齐、SRT/VTT/TXT 序列化。
**只用 stdlib,不 import 任何重依赖** —— 重依赖在 subtitle_asr.py(单独子进程)。
纯函数、无副作用,便于单测与 CLI 调试(对齐 tts.py / vision.py 的接缝风格)。

退出码(见 `_contract`):
  0 成功;1 业务失败(入参非法);2 环境异常

用法:
  python3 -m wchat_py.subtitle split <mode> <keep_punct> <max_chars>   # stdin=文稿 -> stdout=JSON 短语
  python3 -m wchat_py.subtitle align                                    # stdin=JSON{phrases,char_times} -> JSON 时间
  python3 -m wchat_py.subtitle serialize <fmt>                          # stdin=JSON[{s,e,t}] -> 字幕文本
"""

from __future__ import annotations

import json
import os
import re
import sys

from . import _contract

# 句末标点(整句边界)
_SENT_END = "。！？!?…"
# 全部断条标点(逗号等次级标点也算)
_BREAK = "，。、；：！？,.!?;:～~…—"
# 可发音字符:中文/英文/数字(标点不计)
_SPOKEN = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")

DEFAULT_SPLIT = "punctuation"
DEFAULT_MAX_CHARS = 18
DEFAULT_FORMAT = "srt"
DEFAULT_MODEL = "small"


def spoken_count(s):
    """可发音字符数(中文/英文/数字),标点与空白不计。"""
    return len(_SPOKEN.findall(s or ""))


def _chop(seg, max_chars):
    """把一条超长文本按字数上限二次切。

    优先在标点处切(不把词/短语劈开);整段没有标点可用才按字数均分。
    """
    n = spoken_count(seg)
    if max_chars <= 0 or n <= max_chars:
        return [seg]
    # ① 先按标点拆成"以标点为界"的子段;若拆出多段,逐段递归(单段仍超长就再均分)。
    pieces, buf = [], ""
    for ch in seg:
        buf += ch
        if ch in _BREAK:
            pieces.append(buf)
            buf = ""
    if buf:
        pieces.append(buf)
    if len(pieces) > 1:
        out = []
        for p in pieces:
            p = p.strip().rstrip(_BREAK).strip()
            if p:
                out.extend(_chop(p, max_chars))
        if out:
            return out
    # ② 没有标点可用 → 按字数均分(切点按字符计)
    parts = max(2, -(-n // max_chars))
    step = max(1, -(-len(seg) // parts))
    return [seg[i:i + step] for i in range(0, len(seg), step) if seg[i:i + step]]


def split_phrases(text, mode=DEFAULT_SPLIT, keep_punct=False, max_chars=DEFAULT_MAX_CHARS):
    """把文稿切成分句条目。

    mode:
      punctuation(默认)= 遇到任一标点就断(逗号/句号/顿号/～ 都算);
      sentence         = 只在句末标点断;
      none             = 整段一条。
    keep_punct=False 时去掉断开处的标点;超长条目再按 max_chars 二次切。
    """
    text = (text or "").strip()
    if not text:
        return []
    if mode == "none":
        raw = [text]
    elif mode == "sentence":
        raw, buf = [], ""
        for ch in text:
            buf += ch
            if ch in _SENT_END:
                raw.append(buf)
                buf = ""
        if buf.strip():
            raw.append(buf)
    else:                                    # punctuation(默认)
        raw, buf = [], ""
        for ch in text:
            buf += ch
            if ch in _BREAK:
                raw.append(buf)
                buf = ""
        if buf.strip():
            raw.append(buf)

    out = []
    for seg in raw:
        seg = seg.strip()
        if not seg:
            continue
        if not keep_punct:
            seg = seg.rstrip(_BREAK).strip()   # 去掉断开处的标点(尾部)
        if not seg:
            continue
        out.extend(_chop(seg, max_chars))
    return out


def char_times_from_words(words):
    """词级时间戳 → 字符级时间轴 [(start,end)]。词内按可发音字符数均分。

    words: [{"start":float,"end":float,"word":str}]。含标点的词只按可发音字符数均分,
    标点不单独占一格(与"字幕只对齐念出来的字"一致)。
    """
    out = []
    for w in words or []:
        try:
            st = float(w.get("start")); en = float(w.get("end"))
        except (TypeError, ValueError):
            continue
        cw = spoken_count(w.get("word") or "")
        if cw <= 0 or en <= st:
            continue
        step = (en - st) / cw
        for k in range(cw):
            out.append((st + step * k, st + step * (k + 1)))
    return out


def align_phrases(phrases, char_times):
    """已知短语 → 时间区间。按"累计字数比例"映射到识别出来的字符时间轴。

    1:1(总字数相等)时逐字精确;不等时按比例取整就近,退化但不崩。
    """
    kc = [spoken_count(p) for p in phrases or []]
    KT = sum(kc)
    RT = len(char_times or [])
    if KT == 0 or RT == 0:
        return []
    out, kacc = [], 0
    for c in kc:
        a = int(round(kacc / KT * RT))
        b = int(round((kacc + c) / KT * RT))
        a = max(0, min(a, RT - 1))
        b = max(a + 1, min(b, RT))
        out.append((char_times[a][0], char_times[b - 1][1]))
        kacc += c
    return out


def continuous(times):
    """无缝衔接:每条结束 = 下一条开始(最后一条保留自身结束)。防倒退。"""
    times = list(times or [])
    if not times:
        return []
    out = []
    for i, (st, en) in enumerate(times):
        if i + 1 < len(times):
            e = times[i + 1][0]
        else:
            e = en
        if e < st:
            e = st
        out.append((st, e))
    return out


def apply_gap(times, gap):
    """条间留空档:第 i 条结束 = min(自身结束, 下一条开始 - gap)。gap<=0 原样返回。"""
    times = list(times or [])
    if not gap or gap <= 0:
        return times
    out = []
    for i, (st, en) in enumerate(times):
        e = en
        if i + 1 < len(times):
            e = min(en, times[i + 1][0] - gap)
        if e < st:
            e = st
        out.append((st, e))
    return out


def fmt_ts(t, sep=","):
    """秒 → 时间码。SRT 用逗号(00:00:01,234),VTT 用点(00:00:01.234)。"""
    if t is None or t < 0:
        t = 0.0
    ms = int(round(float(t) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return "%02d:%02d:%02d%s%03d" % (h, m, s, sep, ms)


def to_srt(items):
    """items: [(start,end,text)] → SRT 文本(UTF-8,无 BOM)。"""
    lines = []
    for i, (st, en, txt) in enumerate(items or []):
        lines += [str(i + 1), "%s --> %s" % (fmt_ts(st), fmt_ts(en)), str(txt), ""]
    return "\n".join(lines)


def to_vtt(items):
    """items: [(start,end,text)] → WebVTT 文本。"""
    lines = ["WEBVTT", ""]
    for (st, en, txt) in items or []:
        lines += ["%s --> %s" % (fmt_ts(st, "."), fmt_ts(en, ".")), str(txt), ""]
    return "\n".join(lines)


def to_txt(items):
    """items: [(start,end,text)] → 纯文本(每行一条)。"""
    return "".join(str(txt) + "\n" for (_s, _e, txt) in (items or []))


def serialize(items, fmt=DEFAULT_FORMAT):
    """按格式序列化。未知格式抛 ValueError。"""
    f = (fmt or DEFAULT_FORMAT).lower()
    if f == "srt":
        return to_srt(items)
    if f == "vtt":
        return to_vtt(items)
    if f == "txt":
        return to_txt(items)
    raise ValueError("不支持的输出格式: %r(仅 srt/vtt/txt)" % fmt)


def default_out_path(work_root, audio_path, fmt=DEFAULT_FORMAT):
    """默认落盘:`<WORK_ROOT>/subtitle_out/<音频名>.<ext>`(在 WORK_ROOT 内,不触发越界确认)。"""
    root = work_root or os.getcwd()
    base = os.path.splitext(os.path.basename(audio_path or "audio"))[0] or "audio"
    return os.path.join(root, "subtitle_out", base + "." + (fmt or DEFAULT_FORMAT).lower())


def fmt_result(path, n, span, mode, model):
    """回给模型的摘要(便于转述给用户)。"""
    return ("✅ 已生成字幕: %s(%d 条 · 覆盖 %.1fs · 模式=%s · 档位=%s)"
            % (path, n, span or 0.0, mode, model))


def model_present(model_dir, size=DEFAULT_MODEL):
    """模型是否已就位(只查目录,不联网)。接受 HF hub 结构或直接目录。"""
    if not model_dir:
        return False
    try:
        base = os.path.join(model_dir, "models--Systran--faster-whisper-" + str(size))
        snap = os.path.join(base, "snapshots")
        if os.path.isdir(snap):
            for d in os.listdir(snap):
                p = os.path.join(snap, d)
                if os.path.isdir(p) and os.listdir(p):
                    return True
            return False
        p2 = os.path.join(model_dir, str(size))
        return os.path.isdir(p2) and bool(os.listdir(p2))
    except OSError:
        return False


# --------------------------------------------------------------------------- CLI
def cmd_split(argv):
    mode = argv[0] if len(argv) > 0 else DEFAULT_SPLIT
    keep = str(argv[1]).lower() in ("1", "true", "yes", "on") if len(argv) > 1 else False
    try:
        mc = int(argv[2]) if len(argv) > 2 and argv[2] else DEFAULT_MAX_CHARS
    except ValueError:
        mc = DEFAULT_MAX_CHARS
    phrases = split_phrases(_contract.read_stdin_text(), mode, keep, mc)
    _contract.write_text(json.dumps(phrases, ensure_ascii=False))
    return _contract.EXIT_OK


def cmd_align(argv):
    try:
        obj = json.loads(_contract.read_stdin_text())
        times = align_phrases(obj.get("phrases") or [], obj.get("char_times") or [])
    except Exception as e:                    # noqa: BLE001
        sys.stderr.write("subtitle align: %s\n" % e)
        return _contract.EXIT_FAIL
    _contract.write_text(json.dumps(times, ensure_ascii=False))
    return _contract.EXIT_OK


def cmd_serialize(argv):
    fmt = argv[0] if len(argv) > 0 else DEFAULT_FORMAT
    try:
        items = json.loads(_contract.read_stdin_text())
        items = [(float(x[0]), float(x[1]), x[2]) for x in items]
        text = serialize(items, fmt)
    except Exception as e:                    # noqa: BLE001
        sys.stderr.write("subtitle serialize: %s\n" % e)
        return _contract.EXIT_FAIL
    _contract.write_text(text)
    return _contract.EXIT_OK


_COMMANDS = {"split": cmd_split, "align": cmd_align, "serialize": cmd_serialize}


def main(argv):
    if not argv or argv[0] not in _COMMANDS:
        sys.stderr.write("subtitle: 未知子命令 %r(可用: %s)\n"
                         % (argv[0] if argv else "", ", ".join(sorted(_COMMANDS))))
        return _contract.EXIT_FAIL
    return _COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))