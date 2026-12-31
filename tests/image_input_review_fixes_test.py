#!/usr/bin/env python3
"""图片上传 / 输入框 review 修复闸门(docs/image-input-review-fixes.md)。

全离线,覆盖:
  1. 图片加载器:坏图/不存在图不再返回原路径冒充 data URL;
  2. parse_placeholders_full:非法占位行被消费并产出警告;保留路径中的零宽字符;
  3. 会话层用户图片:caption 带路径 + 条件指引;失败图跳过不注册;纯图片消息不产生空 text;
  4. pending 队列的结构化图片附件会被 orchestrate 挂上而不是当字面文本;
  5. 模型拒绝图片时自动标记 vision_disabled、收回活图并重试一次;
  6. 拖拽/粘贴路径识别(paste_file_paths)、剪贴板目录隔离与清理;
  7. -img 元命令校验。
"""
import base64
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.environ["WCHAT_API_LOG"] = "0"
os.environ["WCHAT_NO_SETUP"] = "1"

P = F = 0


def ck(name, ok, detail=""):
    global P, F
    if ok:
        P += 1
        print("  ok   %s" % name)
    else:
        F += 1
        print("  FAIL %s%s" % (name, (": " + str(detail)) if detail else ""))


PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+M8AAAMBAQDJ/pLvAAAAAElFTkSuQmCC")

W = tempfile.mkdtemp(prefix="img_input_review_")
os.environ["CT_HOME"] = os.path.join(W, "ct")
os.environ["HOME"] = os.path.join(W, "home")
os.environ["WORK_ROOT"] = os.path.join(W, "proj")
os.makedirs(os.environ["HOME"], exist_ok=True)
os.makedirs(os.environ["WORK_ROOT"], exist_ok=True)
for _k in list(os.environ):
    if _k.startswith("IMG_") or _k in ("AUTO_MODE", "WCHAT_AUTO_MODE",
                                       "WCHAT_AUTO_ASSUME_YES", "TOKEN_THRESHOLD",
                                       "WCHAT_LAST_PROMPT_TOKENS"):
        os.environ.pop(_k, None)

from wchat_py import img as IMG  # noqa: E402
from wchat_py import imgstate as IST  # noqa: E402
from wchat_py import request as REQ  # noqa: E402
from wchat_py import session as SES  # noqa: E402
from wchat_py import repl as REPL  # noqa: E402
from wchat_py import clipimg as CLIP  # noqa: E402


def make_png(path):
    with open(path, "wb") as fh:
        fh.write(PNG_1X1)
    return path


valid = make_png(os.path.join(W, "good.png"))
corrupt = os.path.join(W, "bad.png")
open(corrupt, "wb").write(b"not a png at all")
missing = os.path.join(W, "missing.png")

print("=== 1. 图片加载器:失败不再返回路径 ===")
_r_good = IMG.load_image(valid, 2048)
ck("合法 PNG 生成 data URL",
   bool(_r_good.get("url")) and _r_good["url"].startswith("data:image/png;base64,"),
   _r_good)
ck("不存在文件 url=None 且有 error",
   IMG.load_image(missing, 2048).get("url") is None
   and bool(IMG.load_image(missing, 2048).get("error")))
_r_bad = IMG.load_image(corrupt, 2048)
ck("损坏 .png 被拒(url=None + error,不裸发字节)",
   _r_bad.get("url") is None and bool(_r_bad.get("error")), _r_bad)
ck("向后兼容 load_data_url 失败返回 (None,'',0,0)",
   IMG.load_data_url(missing, 2048) == (None, "", 0, 0))

print("=== 2. parse_placeholders_full:坏占位不泄漏 + 警告 ===")
_t, _imgs, _warns = REPL.parse_placeholders_full(
    "看图\n📋 [图片] %s\u200b\n正常文字" % missing)
ck("坏图片占位被消费且产生警告",
   _imgs == [] and len(_warns) == 1 and "图片未能附加" in _warns[0]
   and "📋 [图片]" not in _t and "正常文字" in _t, (_t, _warns))
_t2, _imgs2, _warns2 = REPL.parse_placeholders_full(
    "📋 [文件] %s\u200b\n后续" % missing)
ck("坏文件占位同样不泄漏,产出警告",
   _imgs2 == [] and len(_warns2) == 1 and "文件未能附加" in _warns2[0]
   and "📋 [文件]" not in _t2, (_t2, _warns2))
# 路径中间带零宽字符(文件名真实存在)不被删掉
zw_path = os.path.join(W, "a\u200bb.png")
make_png(zw_path)
_t3, _imgs3, _warns3 = REPL.parse_placeholders_full("📋 [图片] " + zw_path + "\u200b\nx")
ck("占位行只剥行尾标记,不删路径中间零宽字符",
   _imgs3 == [zw_path] and not _warns3, (_imgs3, _warns3))
ck("prepare_user_input 返回结构化 dict",
   REPL.prepare_user_input("hi")["text"] == "hi"
   and REPL.prepare_user_input("hi")["images"] == [])

print("=== 3. 会话层用户图片:caption / 失败跳过 / 纯图无空 text ===")
IST.reset_image_refs()
_s = SES.Session()
_s.input_images = [valid]
_cap = {}


def _cl_ok(msgs):
    _cap["ms"] = list(msgs)
    return "ok", [], None


_buf = io.StringIO()
with contextlib.redirect_stdout(_buf):
    SES.orchestrate(_s, "看看图", _cl_ok, lambda n, a: "noop")
_user = _cap["ms"][-1]["content"]
ck("用户图片消息带 caption + 路径 + 条件式指引(允许 region 局部放大)",
   ("用户粘贴的图片: %s" % valid) in _user and "不要重复读取整张图" in _user
   and "region" in _user and "看不到时" in _user and "[[IMGREF:" in _user, _user[:260])
_exp = REQ.expand_refs(_cap["ms"], IST.ref_map(), "[图片已回收]", "重读")
_last = _exp[-1]["content"]
ck("请求展开后是 image_url + 非空 text(caption)",
   isinstance(_last, list) and sum(1 for x in _last if x.get("type") == "image_url") == 1
   and any(x.get("type") == "text" and x.get("text") for x in _last), _last)
# 纯图片消息(直接走展开):不产生空 text 部件
_exp2 = REQ.expand_refs([{"role": "user", "content": "[[IMGREF:direct1]]"}],
                        {"direct1": {"url": "data:image/png;base64,AA=="}},
                        "[图片已回收]", "重读")
_parts2 = _exp2[0]["content"]
ck("纯图片消息不产生空 text 部件",
   isinstance(_parts2, list) and len(_parts2) == 1
   and _parts2[0]["type"] == "image_url", _parts2)

IST.reset_image_refs()
_s2 = SES.Session()
_s2.input_images = [missing, corrupt, valid]
_buf2 = io.StringIO()
with contextlib.redirect_stdout(_buf2):
    SES.orchestrate(_s2, "看看图", _cl_ok, lambda n, a: "noop")
_user2 = _cap["ms"][-1]["content"]
ck("坏图不注册(只 live 1 张合法图)+ 屏幕警告 + 消息注记",
   IST.live_stats()[0] == 1 and "图片未能附加" in _buf2.getvalue()
   and "图片未能附加" in _user2, (_buf2.getvalue()[-200:], _user2[:260]))
ck("坏图不会以本地路径冒充 data URL 出现在 ref_map",
   all(str(v.get("url", "")).startswith("data:") or v.get("url") == ""
       for v in IST.ref_map().values()), IST.ref_map())

print("=== 4. pending 队列图片不再变字面文本 ===")
IST.reset_image_refs()
_s3 = SES.Session()
_calls = {"n": 0, "ms": []}


def _cl_tool_then_final(msgs):
    _calls["n"] += 1
    _calls["ms"].append(list(msgs))
    if _calls["n"] == 1:
        return "", [{"id": "c1", "name": "list_dir", "arguments": "{}"}], None
    return "done", [], None


_polled = {"done": False}


def _poll_once():
    if not _polled["done"]:
        _polled["done"] = True
        return [REPL.prepare_user_input("补充图\n📋 [图片] %s\u200b" % valid)]
    return []


os.environ["TOKEN_THRESHOLD"] = "999999"
_with_poll = True
try:
    _r = SES.orchestrate(_s3, "开始", _cl_tool_then_final, lambda n, a: "OUT",
                         poll_queue=_poll_once)
finally:
    os.environ.pop("TOKEN_THRESHOLD", None)
_last_req = _calls["ms"][-1]
_pending_msgs = [m for m in _last_req
                 if m.get("role") == "user"
                 and str(m.get("content") or "").startswith(SES.PENDING_PREFIX)]
ck("orchestrate 消费 pending dict 并保留其图片引用",
   _r == "done" and len(_pending_msgs) == 1
   and "[[IMGREF:" in _pending_msgs[0]["content"]
   and "用户粘贴的图片" in _pending_msgs[0]["content"], repr(_pending_msgs)[:260])

print("=== 5. 模型拒绝图片:记住 vision_disabled + 重试一次不带图 ===")
IST.reset_image_refs()
_s4 = SES.Session()
_s4.input_images = [valid]
_seen = {"n": 0, "ms": []}


def _cl_reject_then_ok(msgs):
    _seen["n"] += 1
    _seen["ms"].append(list(msgs))
    if _seen["n"] == 1:
        return "", [], "The model does not support image input."
    return "fallback-ok", [], None


_buf4 = io.StringIO()
with contextlib.redirect_stdout(_buf4):
    _r4 = SES.orchestrate(_s4, "看图", _cl_reject_then_ok, lambda n, a: "noop")
ck("图片被拒后自动重试一次并成功", _r4 == "fallback-ok" and _seen["n"] == 2,
   (_r4, _seen["n"]))
_m2 = _seen["ms"][-1]
_e2 = REQ.expand_refs(_m2, IST.ref_map(), "[图片已回收]", "重读")
ck("重试请求里不再有 image 部件", REQ.image_parts(_e2) == 0,
   REQ.image_parts(_e2))
ck("会话记住 vision_disabled", getattr(_s4, "vision_disabled", False) is True)
_s4.input_images = [valid]
_seen["n"] = 0
_buf4b = io.StringIO()
with contextlib.redirect_stdout(_buf4b):
    SES.orchestrate(_s4, "再贴一张", _cl_reject_then_ok, lambda n, a: "noop")
ck("vision_disabled 后新图片直接跳过并提示",
   "不支持图片输入" in _buf4b.getvalue() and _seen["n"] == 1
   and "不支持图片输入" in str(_seen["ms"][-1][-1].get("content")),
   (_buf4b.getvalue()[-160:], _seen["n"]))

print("=== 6. 拖拽路径识别 / 剪贴板目录隔离与清理 / -img 校验 ===")
ck("paste_file_paths 识别单个绝对文件路径",
   REPL.paste_file_paths(valid) == [valid], REPL.paste_file_paths(valid))
ck("paste_file_paths 支持引号与多文件",
   REPL.paste_file_paths('"%s"\n%s' % (valid, corrupt)) == [valid, corrupt])
ck("paste_file_paths 普通文本/不存在路径返回空",
   REPL.paste_file_paths("just one line") == []
   and REPL.paste_file_paths(missing) == [])
_ct = os.environ["CT_HOME"]
_base = CLIP.clip_base_dir()
_old = os.path.join(_base, "999999")
os.makedirs(_old, exist_ok=True)
open(os.path.join(_old, "old.png"), "w").write("x")
_old_t = 1000000000
os.utime(_old, (_old_t, _old_t))
_cur = CLIP.session_clip_dir()
os.makedirs(_cur, exist_ok=True)
open(os.path.join(_cur, "cur.png"), "w").write("y")
_n = CLIP.prune_old_clip_dirs(max_age=10)
ck("prune 只删陈旧目录,保留当前进程目录",
   _n == 1 and not os.path.exists(_old) and os.path.isdir(_cur), (_n, _old, _cur))
ck("会话剪贴板目录按 pid 隔离", _cur.endswith("/" + str(os.getpid()))
   and _cur.startswith(os.path.join(_ct, "clip")), _cur)
CLIP.cleanup_session_clip()
ck("cleanup 删除本会话剪贴板目录", not os.path.exists(_cur))

from wchat_py.session import Session as _Sess  # noqa: E402
from wchat_py.repl import _default_meta  # noqa: E402
_ss = _Sess()
_bimg = io.StringIO()
with contextlib.redirect_stdout(_bimg):
    _default_meta("image", missing, session=_ss)
ck("-img 拒绝不存在的图片(不进 input_images)",
   _ss.input_images == [] and "图片不存在" in _bimg.getvalue(), _bimg.getvalue())
_bimg2 = io.StringIO()
with contextlib.redirect_stdout(_bimg2):
    _default_meta("image", valid, session=_ss)
ck("-img 合法图片进入 input_images", _ss.input_images == [valid], _ss.input_images)

print("=== 7. 图片位置标记:【图N】原位保留 + 编号 caption + 失败/pending/vision_disabled ===")
import re as _re
valid2 = make_png(os.path.join(W, "good2.png"))

# 7.1 解析阶段:占位行原位变【图N】,不再把图片位置信息丢掉
_raw_two = ("请帮我看下第一张图：\n📋 [图片] %s\u200b\n"
            "然后根据第二张图：\n📋 [图片] %s\u200b\n写后续代码" % (valid, valid2))
_tx2, _im2, _w2 = REPL.parse_placeholders_full(_raw_two)
ck("parse: 两个图片占位原地替换为【图1】/【图2】,问题顺序保留",
   _tx2 == "请帮我看下第一张图：\n【图1】\n然后根据第二张图：\n【图2】\n写后续代码"
   and _im2 == [valid, valid2] and not _w2, (_tx2, _im2, _w2))
ck("parse: 路径不出现在正文(仍只走 IMGREF 转述通道)",
   valid not in _tx2 and valid2 not in _tx2, _tx2)
_txo, _imo, _wo = REPL.parse_placeholders_full("📋 [图片] %s\u200b" % valid)
ck("parse: 纯图片消息正文=【图1】(不再变空串)",
   _txo == "【图1】" and _imo == [valid] and not _wo, (_txo, _imo))
_txm, _imm, _wm = REPL.parse_placeholders_full(
    "坏图\n📋 [图片] %s\u200b\n好图\n📋 [图片] %s\u200b\n结束" % (missing, valid))
ck("parse: 坏占位被消费且不占编号;后续合法图仍从【图1】开始",
   _imm == [valid] and len(_wm) == 1
   and "【图1】" in _txm and "【图2】" not in _txm
   and "📋 [图片]" not in _txm
   and "坏图\n好图\n【图1】\n结束" == _txm, (_txm, _imm, _wm))
_prep = REPL.prepare_user_input(_raw_two)
ck("prepare_user_input: 文本带位置标记,图片列表按同序",
   _prep["text"] == _tx2 and _prep["images"] == [valid, valid2]
   and not _prep["warnings"], _prep)

# 7.2 会话层:caption 原地替换同名【图N】,不再全部堆到消息末尾
IST.reset_image_refs()
_uc, _ok, _sh, _wc = SES._attach_user_images(_tx2, _im2)
_refs_u = _re.findall(r"\[\[IMGREF:([A-Za-z0-9_]+)\]\]", _uc)
ck("attach: 两个编号块都成功,IMGREF 数量=2",
   _ok == 2 and len(_refs_u) == 2 and not _wc and not _sh,
   (_ok, _refs_u, _wc))
ck("attach: 图1/图2说明各留在原问题旁边(不再都追加末尾)",
   _uc.index("请帮我看下第一张图") < _uc.index("【图1】")
   < _uc.index("用户粘贴的图片: %s" % valid)
   < _uc.index("然后根据第二张图")
   < _uc.index("【图2】")
   < _uc.index("用户粘贴的图片: %s" % valid2)
   < _uc.index("写后续代码"), _uc)
ck("attach: 编号 caption 仍含原路径与条件式指引",
   ("用户粘贴的图片: %s" % valid) in _uc
   and ("用户粘贴的图片: %s" % valid2) in _uc
   and "不要重复读取整张图" in _uc and "region" in _uc, _uc[:400])

# 7.3 请求展开后:text 部件仍保留每个【图N】的位置,图片按图1→图2顺序前置
_exp_u = REQ.expand_refs([{"role": "user", "content": _uc}],
                         IST.ref_map(), "[图片已回收]", "重读")[0]["content"]
_imgs_u = [x for x in _exp_u if x.get("type") == "image_url"]
_txt_u = [x for x in _exp_u if x.get("type") == "text"]
ck("expand_refs: 两张图前置且数量=2,无 [[IMGREF]] 字面量泄漏",
   len(_imgs_u) == 2 and len(_txt_u) == 1
   and "[[IMGREF:" not in _txt_u[0]["text"], repr(_exp_u)[:300])
_txt_ut = _txt_u[0]["text"]
ck("expand_refs: text 部件里【图1】/【图2】及说明仍在原问题位置",
   _txt_ut.index("请帮我看下第一张图") < _txt_ut.index("【图1】")
   < _txt_ut.index("用户粘贴的图片: %s" % valid)
   < _txt_ut.index("然后根据第二张图")
   < _txt_ut.index("【图2】")
   < _txt_ut.index("用户粘贴的图片: %s" % valid2)
   < _txt_ut.index("写后续代码"), _txt_ut)

# 7.4 全链路 session_text_handler:raw 文本 → parse 【图N】→ attach → 模型收到消息
IST.reset_image_refs()
_sh_s = SES.Session()
_sh_cap = {}


def _sh_cl(msgs):
    _sh_cap["msgs"] = list(msgs)
    return "ok", [], None


_sh_out = io.StringIO()
_h7 = REPL.session_text_handler(_sh_s, _sh_cl, lambda n, a: "", out=_sh_out)
with contextlib.redirect_stdout(_sh_out):
    _h7(_raw_two)
_sh_um = _sh_cap["msgs"][-1]["content"]
ck("session_text_handler 全链路:模型消息含原位【图1】【图2】+各自 caption",
   "请帮我看下第一张图：\n【图1】\n用户粘贴的图片: %s" % valid in _sh_um
   and "然后根据第二张图：\n【图2】\n用户粘贴的图片: %s" % valid2 in _sh_um
   and _sh_um.index(valid) < _sh_um.index("然后根据第二张图")
   and _sh_s.input_images == [], repr(_sh_um)[:400])

# 7.5 解析通过的图若解码失败(坏内容 .png):保留编号位置并明确未能附加,后续图编号不乱
IST.reset_image_refs()
_raw_bad_ok = ("前\n📋 [图片] %s\u200b\n后\n📋 [图片] %s\u200b\n尾" % (corrupt, valid))
_txb, _imb, _wb = REPL.parse_placeholders_full(_raw_bad_ok)
ck("parse: 坏内容 .png(扩展名合法)也先占位编号图1/图2",
   _imb == [corrupt, valid] and "【图1】" in _txb and "【图2】" in _txb, (_txb, _imb))
with contextlib.redirect_stdout(io.StringIO()):
    _ucb, _okb, _shb, _wcb = SES._attach_user_images(_txb, _imb)
ck("attach: 解码失败图原位换成【图1：图片未能附加】,成功图仍是【图2】并带正确 caption",
   _okb == 1 and len(_wcb) == 1 and "图片未能附加" in _wcb[0]
   and "【图1：图片未能附加" in _ucb
   and "【图2】\n用户粘贴的图片: %s" % valid in _ucb
   and _ucb.index("前") < _ucb.index("【图1：图片未能附加") < _ucb.index("后")
   < _ucb.index("【图2】") < _ucb.index("尾")
   and _re.findall(r"\[\[IMGREF:([A-Za-z0-9_]+)\]\]", _ucb) and len(_re.findall(r"\[\[IMGREF:([A-Za-z0-9_]+)\]\]", _ucb)) == 1,
   (_ucb, _wcb))

# 7.6 pending 多条各带图:合并进一条消息时编号跨条全局递增,不重复图1
IST.reset_image_refs()
_sp7 = SES.Session()
_cp7 = {"n": 0, "ms": []}


def _cl7(msgs):
    _cp7["n"] += 1
    _cp7["ms"].append(list(msgs))
    if _cp7["n"] == 1:
        return "", [{"id": "c7", "name": "list_dir", "arguments": "{}"}], None
    return "done7", [], None


_it7 = [
    REPL.prepare_user_input("第一问\n📋 [图片] %s\u200b" % valid),
    REPL.prepare_user_input("第二问\n📋 [图片] %s\u200b" % valid2),
]
_done7 = {"v": False}


def _poll7():
    if not _done7["v"]:
        _done7["v"] = True
        return list(_it7)
    return []


os.environ["TOKEN_THRESHOLD"] = "999999"
try:
    with contextlib.redirect_stdout(io.StringIO()):
        _r7 = SES.orchestrate(_sp7, "开始", _cl7, lambda n, a: "OUT7", poll_queue=_poll7)
finally:
    os.environ.pop("TOKEN_THRESHOLD", None)
_pm7 = [m for m in _cp7["ms"][-1] if m.get("role") == "user"
        and str(m.get("content") or "").startswith(SES.PENDING_PREFIX)]
_pmc7 = _pm7[0]["content"] if _pm7 else ""
ck("pending 两条带图合并:第一问→【图1】/第一张,第二问→【图2】/第二张(不重号)",
   _r7 == "done7" and bool(_pm7)
   and "第一问\n【图1】\n用户粘贴的图片: %s" % valid in _pmc7
   and "第二问\n【图2】\n用户粘贴的图片: %s" % valid2 in _pmc7
   and _pmc7.count("【图1】") == 1 and _pmc7.count("【图2】") == 1
   and _pmc7.index("第一问") < _pmc7.index("【图1】")
   < _pmc7.index("第二问") < _pmc7.index("【图2】"), repr(_pmc7)[:500])

# 7.6b 主消息已有图 + 多轮 pending 带图:编号跨主消息/轮次全局递增,不重号
IST.reset_image_refs()
_sp7b = SES.Session()
_sp7b.input_images = [valid]
_cp7b = {"n": 0, "ms": []}


def _cl7b(msgs):
    _cp7b["n"] += 1
    _cp7b["ms"].append(list(msgs))
    if _cp7b["n"] <= 2:
        return "", [{"id": "c7b%d" % _cp7b["n"], "name": "list_dir", "arguments": "{}"}], None
    return "done7b", [], None


_it7b = [
    REPL.prepare_user_input("第一补充\n📋 [图片] %s\u200b" % valid2),
    REPL.prepare_user_input("第二补充\n📋 [图片] %s\u200b" % valid),
]
_done7b = {"n": 0}


def _poll7b():
    if _done7b["n"] < 2:
        _done7b["n"] += 1
        return [_it7b[_done7b["n"] - 1]]
    return []


os.environ["TOKEN_THRESHOLD"] = "999999"
try:
    with contextlib.redirect_stdout(io.StringIO()):
        _r7b = SES.orchestrate(_sp7b, "主问", _cl7b, lambda n, a: "OUT7b", poll_queue=_poll7b)
finally:
    os.environ.pop("TOKEN_THRESHOLD", None)
_last_msgs7b = _cp7b["ms"][-1]
_main_u7b = [m.get("content") or "" for m in _last_msgs7b
             if m.get("role") == "user" and not str(m.get("content") or "").startswith(SES.PENDING_PREFIX)]
_pends7b = [m.get("content") or "" for m in _last_msgs7b
            if m.get("role") == "user" and str(m.get("content") or "").startswith(SES.PENDING_PREFIX)]
ck("主消息图1 + 两轮 pending 依次图2/图3(不重号、不冒号)",
   _r7b == "done7b" and len(_main_u7b) == 1 and "【图1】\n用户粘贴的图片: %s" % valid in _main_u7b[0]
   and len(_pends7b) == 2
   and "第一补充\n【图2】\n用户粘贴的图片: %s" % valid2 in _pends7b[0]
   and "第二补充\n【图3】\n用户粘贴的图片: %s" % valid in _pends7b[1]
   and "【图1】" not in _pends7b[0] and "【图1】" not in _pends7b[1]
   and _pends7b[0].count("【图2】") == 1 and _pends7b[1].count("【图3】") == 1,
   repr((_main_u7b, _pends7b))[:600])

# 7.7 vision_disabled:编号标记换成未发送说明,不留悬空【图N】
IST.reset_image_refs()
_sv7 = SES.Session()
_sv7.vision_disabled = True
_sv7.input_images = [valid, valid2]
_cv7 = {}


def _clv7(msgs):
    _cv7["msgs"] = list(msgs)
    return "okv7", [], None


with contextlib.redirect_stdout(io.StringIO()):
    SES.orchestrate(_sv7, _tx2, _clv7, lambda n, a: "noop")
_uv7 = _cv7["msgs"][-1]["content"]
ck("vision_disabled: 原位【图N】替换成未发送说明,无悬空编号/仍说明跳过 2 张",
   "【图1：图片未发送（当前模型不支持图片输入）】" in _uv7
   and "【图2：图片未发送（当前模型不支持图片输入）】" in _uv7
   and "【图1】" not in _uv7 and "【图2】" not in _uv7
   and "已跳过 2 张图片" in _uv7, repr(_uv7)[:400])

# 7.8 旧调用兼容:直接 session.input_images 且正文无【图N】→ 仍追加编号图1说明
IST.reset_image_refs()
_sd7 = SES.Session()
_sd7.input_images = [valid]
_cd7 = {}


def _cld7(msgs):
    _cd7["msgs"] = list(msgs)
    return "okd7", [], None


with contextlib.redirect_stdout(io.StringIO()):
    SES.orchestrate(_sd7, "没有位置标记的旧调用", _cld7, lambda n, a: "noop")
_ud7 = _cd7["msgs"][-1]["content"]
ck("直接 input_images 无标记仍兼容:正文后追加【图1】+caption",
   "没有位置标记的旧调用" in _ud7
   and "【图1】\n用户粘贴的图片: %s" % valid in _ud7
   and "[[IMGREF:" in _ud7, repr(_ud7)[:300])

shutil.rmtree(W, ignore_errors=True)
print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
sys.exit(0 if F == 0 else 1)
