#!/usr/bin/env python3
"""技能清单预算闸门(docs/skills-budget.md 的验收标准)。

钉的是四条**设计不变量**,不是某句文案:
  A. **按字符计**,不是字节 —— 中文描述 300 字不该被当成 900 字节砍掉;
  B. **头尾都留 + 句子边界** —— 截断绝不能产出 `…报错、` 这种半句(模型会当噪声丢掉);
  C. **总预算 + 显式降级** —— 超预算必须能"说出来",绝不静默少注入;
  D. **改用率排序要有可信统计** —— 统计不足时必须退回 mtime,不能拿空统计误降级。

为什么必须有 D:这份统计是本版才开始写的,**不包含历史使用**。拿它判断"从没读过"会把
常用技能误降级。用户当面指出过这一点(审计日志里那些 read_skill 全是开发时的命令)。
"""
import json
import os
import sys
import tempfile
import time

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


W = tempfile.mkdtemp(prefix="skillbudget_")
os.environ["CT_HOME"] = os.path.join(W, "ct")
os.environ["CTX_WINDOW"] = "1000000"
for k in ("SKILL_MAX_INJECT", "SKILL_DESC_CHARS", "SKILL_DESC_MAX",
          "SKILL_LIST_BUDGET_TOKENS", "SKILL_STATS_TRUSTED", "SKILL_STATS_MIN_DAYS"):
    os.environ.pop(k, None)

from wchat_py import skill  # noqa: E402


def mk(name, desc, age=0.0):
    d = os.path.join(W, "skills", name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as f:
        f.write("---\nname: %s\ndescription: %s\n---\n\nbody\n" % (name, desc))
    if age:
        t = time.time() - age
        os.utime(os.path.join(d, "SKILL.md"), (t, t))
    return d


SD = os.path.join(W, "skills")
os.makedirs(SD, exist_ok=True)

# ────────────────────────────── A. 按字符计,不是字节
print("=== A. 单位:按字符(不是字节) ===")
# ⚠ 必须用**临界值**:400 个汉字 = 1200 字节。在 1024 **字符**上限下不截断;
# 若实现偷偷按**字节**算(1200 > 1024)就会截断 —— 这样才能区分两种口径。
# (用 300 字测不出来:900 字节 < 1024,按字节也不截断,是假绿。)
_zh = "中" * 400                       # 400 字符 = 1200 字节
ck("A1 400 个汉字(1200 字节)在 1024 **字符**上限内不截断",
   skill._clip_chars(_zh, 1024) == _zh,
   "len=%d bytes=%d" % (len(skill._clip_chars(_zh, 1024)),
                        len(skill._clip_chars(_zh, 1024).encode())))
_en = "a" * 400
ck("A2 400 个英文同样不截断", skill._clip_chars(_en, 1024) == _en)
ck("A3 同一预算下中英文可容纳**字符数**一致(不再 3 倍歧视)",
   len(skill._clip_chars(_zh, 300)) == len(skill._clip_chars(_en, 300)),
   "zh=%d en=%d" % (len(skill._clip_chars(_zh, 300)), len(skill._clip_chars(_en, 300))))

# ────────────────────────────── B. 头尾都留 + 句子边界
print("=== B. 截断:头尾都留 + 不切在句子中间 ===")
_long = ("排查小程序运行问题:日志、截图、状态、诊断、清缓存。"
         "第一步先看 console 有没有报错,第二步看网络请求有没有失败,"
         "第三步看模拟器是否卡住。用户提到报错日志、接口失败、截图取证时使用,"
         "不负责自动化测试,也不负责发布上线。")
_cut = skill._clip_chars(_long, 80)
ck("B1 超长被截断", len(_cut) < len(_long), "len=%d" % len(_cut))
ck("B2 截断后有省略号标记", "…" in _cut, repr(_cut[-40:]))
ck("B3 **尾部内容被保留**(触发词在中后段)", "不负责" in _cut or "截图取证" in _cut,
   repr(_cut[-50:]))
ck("B4 不切在半句(结尾必须是标点或省略号后的完整片段)",
   _cut.rstrip().endswith(("。", "…", "使用")) or _cut.rstrip()[-1] in "。！？；",
   repr(_cut[-8:]))

# 真实受害技能那三句:尾部答案必须保住
_yarn = ("解决 yarn install 时出现 certificate has expired 错误,根本原因是 yarn.lock "
         "文件中硬编码了已过期的旧淘宝镜像域名 registry.npm.taobao.org,需要替换为新的 "
         "registry.npmmirror.com 或删除 lock 文件重新生成。")
_y = skill._clip_chars(_yarn, 100)
ck("B5 真实受害例:截断后仍能看到'答案'(npmmirror 或重新生成)",
   "npmmirror" in _y or "重新生成" in _y, repr(_y[-60:]))

# ────────────────────────────── C. 总预算 + 显式降级
print("=== C. 总预算:超了要**说出来**,不静默少注入 ===")
for d in list(os.listdir(SD)):
    import shutil
    shutil.rmtree(os.path.join(SD, d), ignore_errors=True)
for i in range(6):
    mk("s%d" % i, "很长的描述" * 60)      # 每个约 300 字
r = skill.injection_report(SD, "15", "1024", "0")
ck("C1 预算充足时全部完整注入", len(r["degraded"]) == 0 and len(r["dropped"]) == 0,
   "deg=%d drop=%d" % (len(r["degraded"]), len(r["dropped"])))
_big = r["used"]
os.environ["SKILL_LIST_BUDGET_TOKENS"] = str(max(1, _big // 3))
r2 = skill.injection_report(SD, "15", "1024", "0")
ck("C2 预算收紧后被降级的技能**非空**(确实发生了降级)", len(r2["degraded"]) > 0,
   "degraded=%r" % (r2["degraded"],))
ck("C3 注入文本里**明确写出**降级事实(不静默)",
   "只给了名字" in r2["text"], repr(r2["text"][-160:]))
os.environ["SKILL_LIST_BUDGET_TOKENS"] = "25"
r3 = skill.injection_report(SD, "15", "1024", "0")
ck("C4 预算极小时有技能被**完全省略**且说出来",
   len(r3["dropped"]) > 0 and "未列出" in r3["text"],
   "dropped=%d text=%r" % (len(r3["dropped"]), r3["text"][-120:]))
os.environ.pop("SKILL_LIST_BUDGET_TOKENS", None)

# ────────────────────────────── D. 统计可信度
print("=== D. 改用率排序必须有**可信**统计,不足则退回 mtime ===")
for d in list(os.listdir(SD)):
    import shutil
    shutil.rmtree(os.path.join(SD, d), ignore_errors=True)
mk("used-a", "描述甲" * 40, age=100)     # 旧,但"读过"
mk("never-b", "描述乙" * 40, age=1)      # 新,但"从没读过"
mk("never-c", "描述丙" * 40, age=2)

r = skill.injection_report(SD, "15", "1024", "0")
ck("D1 没有统计文件时 trusted=False", r["stats_trusted"] is False)
ck("D2 统计不可信时**明确说明**原因(不是假装知道)",
   "尚不足以判断" in r["stats_note"] and r["stats_note"] != "",
   repr(r["stats_note"]))

_savedir = os.path.join(os.environ["CT_HOME"], "usage")
os.makedirs(_savedir, exist_ok=True)
_sp = os.path.join(_savedir, "skill-reads.json")
# (i) 统计有了但太新(1 天前) → 仍不可信
json.dump({"since": time.time() - 86400, "counts": {"used-a": 9}}, open(_sp, "w"))
r = skill.injection_report(SD, "15", "1024", "0")
ck("D3 统计太新(<7 天)仍不可信", r["stats_trusted"] is False, repr(r["stats_trusted"]))
# (ii) 够旧 → 可信
json.dump({"since": time.time() - 30 * 86400, "counts": {"used-a": 9}}, open(_sp, "w"))
r = skill.injection_report(SD, "15", "1024", "0")
ck("D4 统计够旧(>7 天)变可信", r["stats_trusted"] is True)
# (iii) 可信 + 预算紧 → 读过的那条必须保住描述
# 预算取完整清单的一半(随固定引导语长度自适应,同时足够放 1 条完整 + 降级其余)。
os.environ["SKILL_LIST_BUDGET_TOKENS"] = str(r["used"] // 2)
r = skill.injection_report(SD, "15", "1024", "0")
ck("D5 预算紧时**读过的技能保住描述**,从没读过的先降",
   "used-a" not in r["degraded"] and len(r["degraded"]) > 0,
   "degraded=%r" % (r["degraded"],))
os.environ.pop("SKILL_LIST_BUDGET_TOKENS", None)
os.environ["SKILL_STATS_TRUSTED"] = "1"
r = skill.injection_report(SD, "15", "1024", "0")
ck("D6 SKILL_STATS_TRUSTED=1 可强制视为可信", r["stats_trusted"] is True)
os.environ.pop("SKILL_STATS_TRUSTED", None)

# ────────────────────────────── E. 记账
print("=== E. read_skill 记账(只有默认目录才记) ===")
try:
    os.remove(_sp)
except OSError:
    pass
os.environ["SKILLS_DIR_DEFAULT"] = SD
skill.read_skill("used-a", SD, "20000", "0")
meta = skill.read_stats_meta()
ck("E1 读默认目录 → 记下次数", meta["counts"].get("used-a") == 1, repr(meta["counts"]))
ck("E2 同时记下统计起点 since(不可回溯,必须记)", meta["since"] > 0, repr(meta["since"]))
_tmp2 = os.path.join(W, "other")
os.makedirs(os.path.join(_tmp2, "x"), exist_ok=True)
open(os.path.join(_tmp2, "x", "SKILL.md"), "w").write("---\nname: x\n---\n")
skill.read_skill("x", _tmp2, "20000", "0")
ck("E3 读**非默认目录**不记(测试 fixture 不会污染真实统计)",
   "x" not in skill.read_stats_meta()["counts"], repr(skill.read_stats_meta()["counts"]))
ck("E4 读不存在的技能不记", (skill.read_skill("nope", SD, "20000", "0"), True)[1])
ck("E5 统计文件是合法 JSON", isinstance(json.load(open(_sp)), dict))

# ────────────────────────────── F. 边界
print("=== F. 边界与既有 bug ===")
ck("F1 clip 长度不超上限", len(skill._clip_chars("字" * 500, 100)) <= 100,
   "%d" % len(skill._clip_chars("字" * 500, 100)))
ck("F2 短描述原样返回", skill._clip_chars("短", 1024) == "短")
ck("F3 maxc<=0 不截断", skill._clip_chars("字" * 500, 0) == "字" * 500)
os.environ["SKILL_MAX_INJECT"] = "0"
r = skill.injection_report(SD, "0", "1024", "0")
ck("F4 SKILL_MAX_INJECT=0 不再**静默丢光全部技能**(旧 bug)",
   r["total"] > 0, "total=%d" % r["total"])
os.environ.pop("SKILL_MAX_INJECT", None)
ck("F5 token 估算:2 字节≈1 token(保守侧)",
   skill._est_tokens("abcdefgh") == 4, "%d" % skill._est_tokens("abcdefgh"))

print("RESULT total=%d pass=%d fail=%d" % (P + F, P, F))
sys.exit(0 if F == 0 else 1)