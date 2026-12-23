#!/usr/bin/env python3
"""剩余模块 review 修复闸门(docs/remaining-review-fixes.md)。

覆盖本轮 review 剩余部分发现并已修的问题:
  1. write_file 写入失败不再假成功;write_file/edit_file 不再多补/丢掉尾换行;
     edit_file 拒绝非 UTF-8 文件;
  2. list_dir / read_file / grep 输出改用真换行;grep 错误不再伪装成“未找到”;
  3. auto=read 档位纳入 auto_tiers,approve._path_guard 双识别 WCHAT_AUTO_MODE;
  4. msg.auth_add keep=0 不再复制 system/整段历史;
  5. runtime._load_ct_config 有环境 key 时仍加载配置文件其它项;
     reload_ct_config 对缺项模型组 fail-closed;
  6. webs.html_to_text 保留 <pre> 缩进;decode_html 按 charset 解码;
  7. TUI 视频首帧缓存按会话隔离、陈旧清理与退出清理。
"""
import codecs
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


from wchat_py import tools_run as TR  # noqa: E402
from wchat_py import filefmt as FF  # noqa: E402
from wchat_py import msg as MSG  # noqa: E402
from wchat_py import session as SES  # noqa: E402
from wchat_py import approve as APP  # noqa: E402
from wchat_py import runtime as RT  # noqa: E402
from wchat_py import setup as SETUP  # noqa: E402
from wchat_py import webs as WEBS  # noqa: E402

W = tempfile.mkdtemp(prefix="remaining_review_")
os.environ["CT_HOME"] = os.path.join(W, "ct")
os.environ["HOME"] = os.path.join(W, "home")
os.environ["WORK_ROOT"] = os.path.join(W, "proj")
os.makedirs(os.environ["HOME"], exist_ok=True)
os.makedirs(os.environ["WORK_ROOT"], exist_ok=True)

print("=== 1. write_file / edit_file ===")
_d = os.path.join(W, "files")
os.makedirs(_d, exist_ok=True)
# write_file 目标为目录 -> open 失败,必须报错而不是假成功
_r, _ = TR.write_file(_d, "files", "x", W)
ck("write_file 写入失败返回明确错误(不假报成功)",
   _r.startswith("错误:") and "写入文件失败" in _r, _r[:120])
_p = os.path.join(_d, "t.txt")
_r, _ = TR.write_file(_p, "t.txt", "a\n", _d)
ck("write_file 结尾已有换行时不再多补一行",
   _r.startswith("✅") and open(_p, "rb").read() == b"a\n",
   (open(_p, "rb").read(), _r[:80]))
_r, _ = TR.write_file(_p, "t.txt", "b", _d)
ck("write_file 无结尾换行时补一个换行",
   open(_p, "rb").read() == b"b\n", open(_p, "rb").read())
# edit_file 保留尾部换行
_p2 = os.path.join(_d, "e.txt")
open(_p2, "wb").write(b"x\nY\nz\n")
_r, _ = TR.edit_file(_p2, "e.txt", "Y", "M", _d)
ck("edit_file 保留原文件尾部换行",
   _r.startswith("✅") and open(_p2, "rb").read() == b"x\nM\nz\n",
   (open(_p2, "rb").read(), _r[:80]))
# edit_file 非 UTF-8 拒绝,不把替换字符写回
_p3 = os.path.join(_d, "latin.txt")
open(_p3, "wb").write(b"caf\xe9\n")
_r, _ = TR.edit_file(_p3, "latin.txt", "caf", "CAF", _d)
ck("edit_file 拒绝非 UTF-8 文件且不改盘",
   _r.startswith("错误:") and "UTF-8" in _r and open(_p3, "rb").read() == b"caf\xe9\n",
   (_r[:120], open(_p3, "rb").read()))

print("=== 2. list_dir / read_file / grep 真换行与错误归因 ===")
_r, _ = TR.list_dir(_d, "files")
ck("list_dir 输出是真换行(不含字面 backslash-n)",
   "\\n" not in _r and "\n[文件]\n" in _r, repr(_r[:120]))
_f = os.path.join(_d, "lines.txt")
open(_f, "w", encoding="utf-8").write("one\ntwo\n")
_j = FF.read_fmt(_f, "lines.txt", 1, 0, 30000)
ck("read_file 头部是真换行(不含字面 backslash-n)",
   "\\n" not in _j["content"] and "共 2 行:\n\n" in _j["content"], repr(_j["content"][:80]))
_g = TR.grep("one", _d, 200, 500, _d)[0]
ck("grep 成功输出是真换行", "\\n" not in _g and "的结果:\n" in _g, repr(_g[:120]))
_g2 = TR.grep("[", _d, 200, 500, _d)[0]
ck("grep 非法正则明确报执行失败(不再说未找到匹配)",
   _g2.startswith("错误:") and "grep 执行失败" in _g2, _g2[:160])

print("=== 3. auto=read 档位与 WCHAT_AUTO_MODE 双识别 ===")
ck("Session 默认 auto_tiers 含 read",
   "read" in SES.Session().auto_tiers, SES.Session().auto_tiers)
_sa = SES.Session()
ck("enter_auto 接受 read 档", SES.enter_auto(_sa, "read") == "read")
import pwd as _pwd
_actual_home = _pwd.getpwuid(os.getuid()).pw_dir
# 受 TMPDIR 豁免影响,用真实 $HOME 下的临时目录测试路径裁决;用唯一目录避免授权记账命中
_out = tempfile.mkdtemp(prefix="wchat_auto_read_", dir=_actual_home)
_old_env = {k: os.environ.get(k) for k in
            ("AUTO_MODE", "WCHAT_AUTO_MODE", "AUTO_AUDIT_LOG", "WORK_ROOT", "HOME")}
try:
    _tf = os.path.join(_out, "f.txt")
    open(_tf, "w").write("x")
    os.environ["WORK_ROOT"] = W
    os.environ["AUTO_AUDIT_LOG"] = os.path.join(W, "auto_read_audit.log")
    os.environ.pop("AUTO_MODE", None)
    os.environ["WCHAT_AUTO_MODE"] = "read"
    _rr = APP._path_guard(_tf, "r")
    ck("WCHAT_AUTO_MODE=read 时越界读自动放行", _rr is None, repr(_rr))
    _rows = [json.loads(x) for x in open(os.environ["AUTO_AUDIT_LOG"], encoding="utf-8")]
    ck("read 档自动放行读写入 auto_allow 审计",
       any(r.get("decision") == "auto_allow" and r.get("path") == _tf for r in _rows),
       _rows[-2:])
    _rw = APP._path_guard(_tf, "rw")
    ck("read 档越界写仍硬墙拒绝(P2)", isinstance(_rw, str) and "硬墙 P2" in _rw, repr(_rw))
finally:
    for k, v in _old_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    shutil.rmtree(_out, ignore_errors=True)

print("=== 4. msg.auth_add keep=0 ===")
_m0 = json.dumps([{"role": "system", "content": "s"},
                  {"role": "user", "content": "u"},
                  {"role": "assistant", "content": "Y"}])
_j0 = json.loads(MSG.auth_add(_m0, "x", "user", 0))
ck("auth_add keep=0 不裁剪且不复制 system",
   [m["content"] for m in _j0] == ["s", "u", "Y", "x"], _j0)
_j1 = json.loads(MSG.auth_add(_m0, "x", "user", 1))
ck("auth_add keep=1 仍按原语义裁剪到 system+最近一组",
   [m["content"] for m in _j1] == ["s", "Y", "x"], _j1)

print("=== 5. 配置加载:env key 不跳过其它配置;缺项组 fail-closed ===")
_cfg_dir = os.path.join(W, "cfgtest")
os.makedirs(_cfg_dir, exist_ok=True)
_cfg = os.path.join(_cfg_dir, "config")
with open(_cfg, "w", encoding="utf-8") as fh:
    fh.write('BASE_URL="https://stub.invalid/v1/chat/completions" # @model g1\n')
    fh.write('WCHAT_API_KEY="sk-from-file" # @model g1\n')
    fh.write('FLASH_MODEL="m1" # @model g1\n')
    fh.write('PRO_MODEL="m1" # @model g1\n')
os.chmod(_cfg, 0o600)
_old = {k: os.environ.get(k) for k in
        ("CT_HOME", "API_KEY", "WCHAT_API_KEY", "BASE_URL", "FLASH_MODEL",
         "PRO_MODEL", "WCHAT_MODEL", "WCHAT_THINKING", "WCHAT_AUTO_MODE")}
try:
    os.environ["CT_HOME"] = _cfg_dir
    os.environ["API_KEY"] = "sk-env"
    for k in ("WCHAT_API_KEY", "BASE_URL", "FLASH_MODEL", "PRO_MODEL"):
        os.environ.pop(k, None)
    RT._load_ct_config()
    ck("env 已有 API_KEY 时仍加载配置文件其它项(BASE_URL/FLASH_MODEL)",
       os.environ.get("BASE_URL", "").startswith("https://stub.invalid") and
       os.environ.get("FLASH_MODEL") == "m1",
       (os.environ.get("BASE_URL"), os.environ.get("FLASH_MODEL")))
    ck("env 已有 API_KEY 时不被文件里的 WCHAT_API_KEY 覆盖",
       os.environ.get("API_KEY") == "sk-env" and "WCHAT_API_KEY" not in os.environ,
       (os.environ.get("API_KEY"), os.environ.get("WCHAT_API_KEY")))
    # 缺项组:reload_ct_config 必须拒绝且不改环境
    with open(_cfg, "w", encoding="utf-8") as fh:
        fh.write('BASE_URL="https://new.invalid/v1/chat/completions" # @model bad\n')
        fh.write('WCHAT_API_KEY="sk-new" # @model bad\n')
    os.chmod(_cfg, 0o600)
    os.environ["BASE_URL"] = "https://keep.invalid/v1/chat/completions"
    raised = False
    try:
        RT.reload_ct_config()
    except RuntimeError as e:
        raised = "FLASH_MODEL" in str(e)
    ck("reload_ct_config 对缺必要键的组 fail-closed 且不改环境",
       raised and os.environ.get("BASE_URL", "").startswith("https://keep.invalid"),
       (raised, os.environ.get("BASE_URL")))
finally:
    for k, v in _old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

print("=== 6. webs html_to_text / decode_html ===")
_h = WEBS.html_to_text("<p>hi</p><pre>  a\n    b</pre>")
ck("html_to_text 保留 <pre> 缩进", "  a\n    b" in _h, repr(_h))
_raw = '<meta charset="gbk"><p>中文</p>'.encode("gbk")
ck("decode_html 按 meta charset 解 GBK",
   "中文" in WEBS.decode_html(_raw), repr(WEBS.decode_html(_raw)))

print("=== 7. TUI 视频帧缓存隔离/清理 ===")
from wchat_py import tui as TUI  # noqa: E402
_old_ct = os.environ.get("CT_HOME")
try:
    os.environ["CT_HOME"] = os.path.join(W, "tui_ct")
    _root = os.path.join(TUI._tui_cache_root(), "video_frame")
    _old_dir = os.path.join(_root, "999999")
    os.makedirs(_old_dir, exist_ok=True)
    open(os.path.join(_old_dir, "f.png"), "w").write("x")
    os.utime(_old_dir, (1000000000, 1000000000))
    _cur = TUI._video_frame_dir()
    os.makedirs(_cur, exist_ok=True)
    _n = TUI._prune_video_frames(max_age=10)
    ck("视频帧缓存 prune 清理陈旧目录并保留本进程目录",
       _n == 1 and not os.path.exists(_old_dir) and os.path.isdir(_cur),
       (_n, _old_dir, _cur))
    ck("视频帧缓存目录按 pid 隔离且位于 CT_HOME 下",
       _cur.endswith("/" + str(os.getpid()))
       and _cur.startswith(os.path.join(os.environ["CT_HOME"], "cache")), _cur)
    TUI._cleanup_video_frames()
    ck("退出清理删除本进程视频帧目录", not os.path.exists(_cur))
finally:
    if _old_ct is None:
        os.environ.pop("CT_HOME", None)
    else:
        os.environ["CT_HOME"] = _old_ct

shutil.rmtree(W, ignore_errors=True)
print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
sys.exit(0 if F == 0 else 1)
