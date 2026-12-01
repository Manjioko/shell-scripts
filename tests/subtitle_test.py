#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""字幕工具闸门(全离线,不装重依赖、不下模型、不联网)。

守 docs/subtitle-tool.md 的契约:
  1. subtitle 纯逻辑:分句三模式 / keep_punct / max_chars 二次切 / 字数守恒。
  2. char_times_from_words:词级 → 字符级时间轴(词内均分,标点不计)。
  3. align_phrases:1:1 精确;字数不齐退化但不崩。
  4. continuous / apply_gap / fmt_ts / to_srt / to_vtt / to_txt / serialize。
  5. default_out_path / model_present / fmt_result。
  6. e2e(桩 subprocess + 桩 find_spec/model_present):经 toolrun._run_tool 真跑,
     断言写出 SRT 内容;缺依赖/缺模型 → 返回安装/下载指引且不崩;非 wav 明确报错。
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.environ["WCHAT_NO_SETUP"] = "1"

P = F = 0


def ck(name, ok, detail=""):
    global P, F
    if ok:
        P += 1
        print("  ok   %s" % name)
    else:
        F += 1
        print("  FAIL %s%s" % (name, ("  ← " + str(detail)) if detail else ""))


import wchat_py.subtitle as S  # noqa: E402

print("=== 1. spoken_count ===")
ck("中文 3 字", S.spoken_count("几块钱") == 3)
ck("标点不计", S.spoken_count("几块钱，好。") == 4, S.spoken_count("几块钱，好。"))
ck("英文/数字计入", S.spoken_count("A1 中") == 3)
ck("空串 0", S.spoken_count("") == 0)

print("=== 2. split_phrases ===")
_txt = "几块钱，治好我生活里的磕磕碰碰。新车怕磕漆。"
_p = S.split_phrases(_txt, "punctuation")
ck("punctuation:遇逗号也断", _p == ["几块钱", "治好我生活里的磕磕碰碰", "新车怕磕漆"], _p)
_ps = S.split_phrases(_txt, "sentence")
ck("sentence:只按句末断", _ps == ["几块钱，治好我生活里的磕磕碰碰", "新车怕磕漆"], _ps)
_pn = S.split_phrases(_txt, "none", max_chars=0)
ck("none:整段一条(max_chars=0 不二次切)", len(_pn) == 1, _pn)
_pk = S.split_phrases("几块钱，好。", "punctuation", keep_punct=True)
ck("keep_punct=True 保留标点", _pk == ["几块钱，", "好。"], _pk)
# 字数守恒(去标点后)
ck("分句字数守恒", sum(S.spoken_count(x) for x in _p) == S.spoken_count(_txt), _p)
# max_chars 二次切
_long = "一二三四五六七八九十一二三四五六七八九十"   # 20 字,无标点
_ch = S.split_phrases(_long, "none", max_chars=8)
ck("max_chars=8:超长被切>=3 段", len(_ch) >= 3, _ch)
ck("max_chars 切后字数守恒", sum(S.spoken_count(x) for x in _ch) == 20,
   [S.spoken_count(x) for x in _ch])
ck("空文本 → []", S.split_phrases("   ") == [])
# 超长句优先在标点处切,不把词/短语劈开
_sent1 = "新车怕磕漆，贴车门上，肉乎乎的，撞到墙也不心疼"   # 20 字 > 18
_sc = S.split_phrases(_sent1, "sentence", max_chars=18)
ck("超长句按标点切(不劈开词)", all(len(x) > 0 for x in _sc) and "肉乎乎的" in "|".join(_sc), _sc)
ck("超长句按标点切后字数守恒", sum(S.spoken_count(x) for x in _sc) == 20,
   [S.spoken_count(x) for x in _sc])

print("=== 3. char_times_from_words ===")
_words = [
    {"start": 0.0, "end": 0.3, "word": "几"},
    {"start": 0.3, "end": 0.6, "word": "块"},
    {"start": 0.6, "end": 1.0, "word": "钱,"},   # 含标点,只 1 个可发音字
    {"start": 1.4, "end": 1.7, "word": "好"},
    {"start": 1.7, "end": 2.0, "word": "好"},
]
_ct = S.char_times_from_words(_words)
ck("字符时间轴长度=5(标点不计)", len(_ct) == 5, len(_ct))
ck("首字起点 0.0", abs(_ct[0][0] - 0.0) < 1e-6, _ct[0])
ck("末字终点 2.0", abs(_ct[-1][1] - 2.0) < 1e-6, _ct[-1])
ck("含标点词不额外占格", abs(_ct[2][1] - 1.0) < 1e-6, _ct[2])

print("=== 4. align_phrases ===")
_times = S.align_phrases(["几块钱", "好好"], _ct)
ck("1:1 首段 [0,1.0]", abs(_times[0][0] - 0.0) < 1e-6 and abs(_times[0][1] - 1.0) < 1e-6, _times[0])
ck("1:1 次段 [1.4,2.0]", abs(_times[1][0] - 1.4) < 1e-6 and abs(_times[1][1] - 2.0) < 1e-6, _times[1])
# 字数不齐:短语字数 5 但 char_times 只 4 → 退化不崩,仍返回 2 段
_ct4 = _ct[:4]
_t4 = S.align_phrases(["几块钱", "好好"], _ct4)
ck("字数不齐:仍返回 2 段(退化)", len(_t4) == 2, _t4)
ck("字数不齐:不越界", all(0 <= a <= b for a, b in _t4), _t4)
ck("空 char_times → []", S.align_phrases(["x"], []) == [])

print("=== 5. continuous / apply_gap ===")
_c = S.continuous([(0.0, 1.0), (1.4, 2.0)])
ck("continuous 首段撑到下段起点", _c == [(0.0, 1.4), (1.4, 2.0)], _c)
_g = S.apply_gap([(0.0, 1.4), (1.4, 2.0)], 0.2)
ck("gap=0.2 首段结束提前", abs(_g[0][1] - 1.2) < 1e-6, _g)
ck("gap 不小于 start", all(e >= s for s, e in _g), _g)
ck("gap=0 原样", S.apply_gap([(0.0, 1.0)], 0) == [(0.0, 1.0)])

print("=== 6. fmt_ts / 序列化 ===")
ck("fmt_ts 逗号", S.fmt_ts(65.5) == "00:01:05,500", S.fmt_ts(65.5))
ck("fmt_ts 点(VTT)", S.fmt_ts(65.5, ".") == "00:01:05.500", S.fmt_ts(65.5, "."))
_items = [(0.0, 1.4, "几块钱"), (1.4, 2.0, "好好")]
_srt = S.to_srt(_items)
ck("SRT 含序号/时间行/文本", "1\n00:00:00,000 --> 00:00:01,400\n几块钱" in _srt, _srt[:80])
ck("SRT 结尾空行", _srt.endswith("\n\n") or _srt.endswith("\n"), repr(_srt[-5:]))
_vtt = S.to_vtt(_items)
ck("VTT 以 WEBVTT 开头", _vtt.startswith("WEBVTT"))
ck("VTT 时间用点", "00:00:00.000 --> 00:00:01.400" in _vtt, _vtt[:80])
_txt = S.to_txt(_items)
ck("TXT 每行一条", _txt == "几块钱\n好好\n", repr(_txt))
ck("serialize('srt')==to_srt", S.serialize(_items, "srt") == _srt)
try:
    S.serialize(_items, "ass")
    ck("未知格式抛 ValueError", False)
except ValueError:
    ck("未知格式抛 ValueError", True)

print("=== 7. default_out_path / model_present / fmt_result ===")
_root = tempfile.mkdtemp(prefix="sub_root_")
_dp = S.default_out_path(_root, "/x/防撞贴短文案.wav", "srt")
ck("默认在 subtitle_out/", os.path.dirname(_dp) == os.path.join(_root, "subtitle_out"), _dp)
ck("文件名同音频名 + 扩展名", os.path.basename(_dp) == "防撞贴短文案.srt", _dp)
_md = tempfile.mkdtemp(prefix="sub_md_")
ck("模型不存在 → False", S.model_present(_md, "small") is False)
# 造一个 HF hub 结构
_snap = os.path.join(_md, "models--Systran--faster-whisper-small", "snapshots", "abc")
os.makedirs(_snap, exist_ok=True)
open(os.path.join(_snap, "model.bin"), "wb").write(b"x")
ck("HF hub 结构有内容 → True", S.model_present(_md, "small") is True)
_fr = S.fmt_result("/x/a.srt", 11, 17.5, "对齐", "small")
ck("fmt_result 含路径/条数/模式/档位",
   "/x/a.srt" in _fr and "11" in _fr and "对齐" in _fr and "small" in _fr, _fr)

print("=== 8. e2e:经 toolrun._run_tool 真跑(桩 subprocess/find_spec/model_present) ===")
from wchat_py import toolrun  # noqa: E402

_work = tempfile.mkdtemp(prefix="sub_work_")
os.environ["WORK_ROOT"] = _work
os.environ["SUBTITLE_MODEL_DIR"] = _md
os.environ["SUBTITLE_MAX_SECONDS"] = "3600"
# 造一个 wav 占位
_wav = os.path.join(_work, "a.wav")
open(_wav, "wb").write(b"RIFF....WAVEfake")
_mp3 = os.path.join(_work, "a.mp3")
open(_mp3, "wb").write(b"ID3fake")

_asr_payload = {
    "duration": 2.0,
    "words": _words,
    "segments": [{"start": 0.0, "end": 2.0, "text": "几块钱,好好"}],
}

_orig_find = importlib.util.find_spec
_orig_run = subprocess.run
_orig_mp = S.model_present


def _fake_find_ok(name, *a, **k):
    if name == "faster_whisper":
        return object()          # 非 None = "已装"
    return _orig_find(name, *a, **k)


class _FakeProc:
    def __init__(self, rc=0, out="", err=""):
        self.returncode = rc
        self.stdout = out
        self.stderr = err


def _fake_run_ok(cmd, *a, **k):
    return _FakeProc(0, json.dumps(_asr_payload, ensure_ascii=False), "")


try:
    importlib.util.find_spec = _fake_find_ok
    S.model_present = lambda md, size="small": True
    subprocess.run = _fake_run_ok
    _out = toolrun._run_tool("audio_to_subtitle", json.dumps(
        {"audio_path": _wav, "text": "几块钱，好好", "out_path": os.path.join(_work, "a.srt")}))
finally:
    importlib.util.find_spec = _orig_find
    subprocess.run = _orig_run
    S.model_present = _orig_mp

_op = os.path.join(_work, "a.srt")
ck("e2e:返回含输出路径", _out and _op in _out, repr(_out)[:160])
ck("e2e:文件已写出", os.path.isfile(_op), _op)
_content = open(_op, encoding="utf-8").read() if os.path.isfile(_op) else ""
ck("e2e:SRT 首条正确", "00:00:00,000 --> 00:00:01,400" in _content and "几块钱" in _content,
   _content[:120])
ck("e2e:SRT 第二条正确", "00:00:01,400 --> 00:00:02,000" in _content and "好好" in _content,
   _content[:120])
ck("e2e:返回含模式=对齐", "对齐" in (_out or ""), repr(_out)[:160])

# 8.2 缺 faster_whisper → 安装指引(不崩、不发请求)
try:
    importlib.util.find_spec = lambda name, *a, **k: (None if name == "faster_whisper"
                                                     else _orig_find(name, *a, **k))
    _miss = toolrun._run_tool("audio_to_subtitle", json.dumps({"audio_path": _wav, "text": "x"}))
finally:
    importlib.util.find_spec = _orig_find
ck("8.2 缺依赖 → 提到 installdeps --subtitle", "installdeps.py --subtitle" in (_miss or ""),
   repr(_miss)[:200])
ck("8.2 缺依赖 → 提示不要重试", "不要重试" in (_miss or ""), repr(_miss)[:200])

# 8.3 有依赖、模型未就绪 → 下载指引
try:
    importlib.util.find_spec = _fake_find_ok
    S.model_present = lambda md, size="small": False
    _nom = toolrun._run_tool("audio_to_subtitle", json.dumps({"audio_path": _wav, "text": "x"}))
finally:
    importlib.util.find_spec = _orig_find
    S.model_present = _orig_mp
ck("8.3 模型未就绪 → 提到 --model", "--model" in (_nom or ""), repr(_nom)[:200])
ck("8.3 模型未就绪 → 提示不要重试", "不要重试" in (_nom or ""), repr(_nom)[:200])

# 8.4 非 wav → 明确报错
_nonwav = toolrun._run_tool("audio_to_subtitle", json.dumps({"audio_path": _mp3, "text": "x"}))
ck("8.4 非 wav → 报错提到 wav", "wav" in (_nonwav or "") and (_nonwav or "").startswith("错误:"),
   repr(_nonwav)[:120])

# 8.5 空 audio_path → 报错
_empty = toolrun._run_tool("audio_to_subtitle", json.dumps({"text": "x"}))
ck("8.5 空 audio_path → 报错", (_empty or "").startswith("错误:"), repr(_empty)[:80])

# 8.5b SUBTITLE_ENABLE=off → 明确报停用
os.environ["SUBTITLE_ENABLE"] = "off"
_off = toolrun._run_tool("audio_to_subtitle", json.dumps({"audio_path": _wav, "text": "x"}))
os.environ["SUBTITLE_ENABLE"] = "on"
ck("8.5b SUBTITLE_ENABLE=off → 报已停用", "已停用" in (_off or ""), repr(_off)[:120])

# 8.6 subprocess 失败 → 归一报错,不崩
try:
    importlib.util.find_spec = _fake_find_ok
    S.model_present = lambda md, size="small": True
    subprocess.run = lambda cmd, *a, **k: _FakeProc(2, "", "boom")
    _berr = toolrun._run_tool("audio_to_subtitle", json.dumps({"audio_path": _wav, "text": "x"}))
finally:
    importlib.util.find_spec = _orig_find
    subprocess.run = _orig_run
    S.model_present = _orig_mp
ck("8.6 ASR 子进程失败 → 报错且提示不要重试",
   (_berr or "").startswith("错误:") and "不要重试" in (_berr or ""), repr(_berr)[:160])

print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
sys.exit(0 if F == 0 else 1)