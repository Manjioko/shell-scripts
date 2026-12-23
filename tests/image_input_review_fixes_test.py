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
ck("用户图片消息带 caption + 路径 + 条件式指引",
   ("用户粘贴的图片: %s" % valid) in _user and "不要重复调用 read_image" in _user
   and "看不到时" in _user and "[[IMGREF:" in _user, _user[:260])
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

shutil.rmtree(W, ignore_errors=True)
print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
sys.exit(0 if F == 0 else 1)
