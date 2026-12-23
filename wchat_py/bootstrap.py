#!/usr/bin/env python3
"""运行时自举:系统 Python 依赖齐全就直用;否则创建/复用 venv 并 re-exec。

设计(每条都对应一次真实事故,改动前先读下面的"为什么"):

  · 常态零安装:用 importlib.util.find_spec 探测(不 import,避免启动变慢);
  · **版本也要判**:只看"模块找得到"会把 openai 1.x 当成"齐全",于是不建 venv,
    跑起来撞 2.x 的 API 差异,报错位置离真因十万八千里。版本区间取自
    requirements.txt(单一真源),不在这里抄第二份。
  · venv 放 ~/.ct/venv(按用户共享),多 tty 共用;首次创建用 fcntl.flock 串行化;
  · `.ready` 记 requirements 哈希 + Python 版本;**并且校验 venv 里的 python 真的
    能执行** —— 只信 marker 的话,base python 被 brew 升级删除后,每次启动都会
    "以为装好了 → re-exec 失败 → 静默什么都不做",永远不会自愈。
  · 坏掉的 venv 一律删除重建(在锁内),不试图修。
  · 安装失败**停下并给可复制的命令**,不静默退回系统 Python —— 回退只会在很远的地方
    变成 ImportError。
  · WCHAT_NO_BOOTSTRAP=1 完全跳过(测试/CI 用);
  · Pillow 视为可选:缺它只影响图片缩放(会退回 sips),不因此建 venv。
"""
import hashlib
import importlib.metadata
import importlib.util
import os
import re
import shutil
import subprocess
import sys

from .version import MIN_PYTHON as MIN_PY   # 最低版本只有一处(version.py),这里不抄第二份

# requirements.txt 是唯一的依赖真源;这里不再抄一份名字列表。
_OPTIONAL = ("pillow",)          # 可选:缺了不建 venv(图片缩放会退回 sips)
_MARK = ".ready"
# 允许 `name[extras]>=x` 形式(如 httpx[socks]):不认 extras 会让**整行被跳过**,
# 于是 httpx 从"必需依赖"里消失,缺它也不建 venv —— 比不写还糟。
_SPEC_RE = re.compile(r"^\s*([A-Za-z0-9_.\-]+)(\[[^\]]*\])?\s*([<>=!~].*)?$")


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _venv_dir():
    return os.environ.get("WCHAT_VENV") or os.path.join(
        os.environ.get("CT_HOME") or os.path.join(os.environ.get("HOME") or "", ".ct"),
        "venv")


def _requirements():
    """requirements.txt -> [(名字, 版本区间)]。读不到就返回空表(交由调用方降级)。"""
    path = os.path.join(_repo_root(), "requirements.txt")
    out = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                line = raw.split("#", 1)[0].strip()
                if not line or line.startswith("-"):
                    continue
                m = _SPEC_RE.match(line)
                if m:
                    out.append((m.group(1), (m.group(3) or "").strip()))
    except OSError:
        pass
    return out


def _required():
    return [n for n, _s in _requirements() if n.lower() not in _OPTIONAL]


def _parse_ver(v):
    """'2.48.0' -> (2,48,0)。非数字段落截断,够用于 >=/</== 这类简单区间。"""
    parts = []
    for seg in str(v or "").split("."):
        m = re.match(r"^(\d+)", seg)
        if not m:
            break
        parts.append(int(m.group(1)))
    return tuple(parts) or (0,)


def _ver_ok(version, spec):
    """判断 version 是否满足 spec(支持逗号分隔的 >=,<=,>,<,==)。空 spec 恒真。

    只用简单比较,不实现完整 PEP 440 —— 依赖表里只有这几种形态,而多写一个
    半吊子的版本解析器比不写更危险。
    """
    ver = _parse_ver(version)
    for piece in (spec or "").split(","):
        piece = piece.strip()
        if not piece:
            continue
        m = re.match(r"^(>=|<=|==|>|<)\s*(.+)$", piece)
        if not m:
            continue                 # 不认识的算子(如 ~=)按不约束处理,不误拒
        op, want = m.group(1), _parse_ver(m.group(2))
        n = max(len(ver), len(want))
        a = ver + (0,) * (n - len(ver))
        b = want + (0,) * (n - len(want))
        if op == ">=" and not a >= b:
            return False
        if op == "<=" and not a <= b:
            return False
        if op == ">" and not a > b:
            return False
        if op == "<" and not a < b:
            return False
        if op == "==" and not a == b:
            return False
    return True


def _installed_version(name):
    """已安装版本;没装/查不到返回空串(不抛)。"""
    for cand in (name, name.replace("_", "-"), name.replace("-", "_")):
        try:
            return importlib.metadata.version(cand)
        except Exception:
            continue
    return ""


def _missing_deps():
    """返回缺失或版本不符的依赖名列表(必需项)。"""
    bad = []
    for name, spec in _requirements():
        if name.lower() in _OPTIONAL:
            continue
        try:
            if importlib.util.find_spec(name) is None:
                bad.append(name)
                continue
        except Exception:
            bad.append(name)
            continue
        v = _installed_version(name)
        if v and not _ver_ok(v, spec):
            bad.append(name)
    return bad


def _deps_ok():
    try:
        return not _missing_deps()
    except Exception:
        return False


def _req_hash():
    """requirements.txt 的内容哈希(16 位)。依赖变一点,哈希就变 → 触发 venv 重建。"""
    req = os.path.join(_repo_root(), "requirements.txt")
    try:
        with open(req, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:16]
    except OSError:
        return "noreq"


def _fingerprint(pyver=None):
    """`.ready` marker:requirements 哈希 + **目标解释器**版本。

    pyver=(major,minor) 时按它算;None = 用当前解释器(默认,写 marker 时就是 venv 的版本)。
    为什么要能指定:从一个旧解释器(如系统 3.9)判断"现成 venv 是否就绪"时,若仍用当前
    进程的 3.9 去算,会永远和 venv 里写的 `py3.12` 对不上 —— 于是明明有可用 venv 却判
    "没装好"、白白重建。见 `_ready_any_py()`。
    """
    maj, mi = pyver if pyver else (sys.version_info.major, sys.version_info.minor)
    return "%s-py%d.%d" % (_req_hash(), maj, mi)


def _venv_python(venv):
    return os.path.join(venv, "bin", "python")


def _venv_ok(venv):
    """venv 里的 python **真的能执行**吗。

    必须是 isfile + X_OK:brew 升级 python 后留下的符号链接是"存在但指向不存在",
    `os.path.exists` / `os.path.isfile` 对断链都返回 False —— 这正是要判的。
    """
    py = _venv_python(venv)
    return bool(py) and os.path.isfile(py) and os.access(py, os.X_OK)


def _ready(venv, pyver=None):
    """marker 匹配 **且** venv 真的可用。只满足一半就重装,不许"以为装好了"。"""
    try:
        with open(os.path.join(venv, _MARK), encoding="utf-8") as f:
            if f.read().strip() != _fingerprint(pyver):
                return False
    except OSError:
        return False
    return _venv_ok(venv)


def _ready_any_py(venv):
    """从**任意**解释器(可能是低于下限的旧版本)判断现成 venv 是否可直接用。

    与 `_ready()` 的区别:不按"当前进程的 python 版本"去比 marker,而是**读 marker 自己
    记的 python 版本**(建 venv 时写的是 venv 的解释器版本),只要求它 >= MIN_PYTHON。
    这样从系统 3.9 起 `./wchat` 也能认出"这台机器已有一个 3.12 的、依赖齐全的 venv",
    直接换进去,而不必先跳到裸露的 brew python 再被二次换进 venv。不 spawn 子进程问版本。
    """
    try:
        with open(os.path.join(venv, _MARK), encoding="utf-8") as f:
            mk = f.read().strip()
    except OSError:
        return False
    if "-py" not in mk:
        return False
    h, py = mk.rsplit("-py", 1)
    if h != _req_hash():
        return False                      # requirements 变了 → 不算就绪(要重建)
    try:
        a, b = py.split(".")[:2]
        pv = (int(a), int(b))
    except (ValueError, IndexError):
        return False
    if not _py_ok(pv):
        return False                      # venv 是旧版本(< 下限)建的 → 不算就绪
    return _venv_ok(venv)


def _brew_prefix():
    """问 brew 自己的 prefix —— Linux/WSL 上是 `/home/linuxbrew/.linuxbrew`。

    只硬编码 `/opt/homebrew`、`/usr/local` 会漏掉整个 Linuxbrew,
    于是 `_base_python` 在 Linux 上找不到 brew 的 python@3.12。
    """
    try:
        r = subprocess.run(["brew", "--prefix"], capture_output=True,
                           text=True, timeout=10)
        if r.returncode == 0 and (r.stdout or "").strip():
            return r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def _base_python():
    """造 venv 用的基础解释器 —— 必须**满足 MIN_PYTHON**,不能"手里有谁用谁"。

    旧实现只在 `sys.executable` 失效时退到 `which("python3")` / `/usr/bin/python3`。
    在本机实测:`which python3` = `/usr/bin/python3` = **3.9.6**(CommandLineTools),
    而 brew 装的是 3.12 —— 于是"brew 升级删了旧 Cellar"这个场景会**静默**造出一个
    3.9 的 venv,与发布/测试用的解释器不同版本。它不报错,只在很久以后以某个
    "在我机器上明明能跑"的形状出现。

    判据:当前解释器**合规就用它**(用户显式选的版本,不越俎代庖);不合规才按
    "越新越先试"的顺序找,每个候选都要过 `_suitable()`(存在 + 可执行 + 版本达标)。
    """
    if _suitable(sys.executable):
        return sys.executable
    cands = [os.environ.get("WCHAT_PYTHON", "")]
    # brew 的 python@3.x(Formula 依赖的那个版本优先 —— 与发布形态一致)
    # prefix 先动态问 brew(Linux/WSL 是 /home/linuxbrew/.linuxbrew),再硬编码兜底
    import glob as _glob
    _pfxs = []
    _bp = _brew_prefix()
    if _bp:
        _pfxs.append(_bp)
    for _p in ("/opt/homebrew", "/usr/local", "/home/linuxbrew/.linuxbrew"):
        if _p not in _pfxs:
            _pfxs.append(_p)
    for _p in _pfxs:
        cands.extend(sorted(_glob.glob(os.path.join(
            _p, "opt", "python@3.*", "bin", "python3.*")), reverse=True))
    for ver in ("3.13", "3.12", "3.11", "3.10"):
        cands.append(shutil.which("python" + ver))
    cands.extend([shutil.which("python3"), shutil.which("python")])
    for _p in _pfxs:
        cands.append(os.path.join(_p, "bin", "python3"))
    cands.append("/usr/bin/python3")
    for c in cands:
        if _suitable(c):
            return c
    _fail("找不到 Python >= %d.%d(当前 %s 是 %s)。\n"
          "   装一个:`brew install python@3.12`,或用 WCHAT_PYTHON=/path/to/python3 指定。"
          % (MIN_PY[0], MIN_PY[1], sys.executable or "(未知)",
             ".".join(str(x) for x in sys.version_info[:3])),
          None)
    return sys.executable or "python3"


def _suitable(exe):
    """解释器可用吗:存在 + 可执行 + **版本 >= MIN_PYTHON**。

    三个条件缺一不可。只判 `os.path.isfile` 会把 brew 升级留下的**断链**当可用
    (那是 exists 唯一漏掉的情形,也是本项目上一次事故的形状);只判可执行会把
    3.9 当成合格,于是"要求 3.12、实际跑 3.9"静默成立。
    """
    if not exe or not os.path.isfile(exe) or not os.access(exe, os.X_OK):
        return False
    # 当前解释器不必 spawn 一次去问版本：它自己的 sys.version_info 就是答案。
    if sys.executable and os.path.abspath(exe) == os.path.abspath(sys.executable):
        return _py_ok(sys.version_info[:2])
    return _py_ok(_py_ver(exe))


def _py_ok(ver):
    """版本元组满足 MIN_PYTHON 吗(纯函数,便于闸门直接喂假版本)。空元组 = 测不出,判不合格。"""
    return bool(ver) and tuple(ver[:2]) >= MIN_PY


def _py_ver(exe):
    """跑一次 `<exe> -c ...` 取 (major, minor);失败返回 ()。

    只有走兜底路径时才会调用(正常启动不会 spawn 子进程) —— 代价可以接受,
    换来的是"绝不把一个跑不起来的解释器写进 venv"。
    """
    try:
        r = subprocess.run([exe, "-c", "import sys;print('%d %d' % sys.version_info[:2])"],
                           timeout=10, capture_output=True, text=True)
        if r.returncode == 0:
            a, b = (r.stdout or "").split()[:2]
            return (int(a), int(b))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return ()


def _log(msg):
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


def _fail(msg, venv=None):
    """首启安装失败:停下来说清楚,不要静默退回系统 Python。

    "继续跑"看起来更友好,实际是把一个**立刻可修**的问题推迟成一个
    在很远的地方才爆的 ImportError —— 那时用户已经不知道是自己环境的问题。
    """
    _log("❌ %s" % msg)
    if venv:
        req = os.path.join(_repo_root(), "requirements.txt")
        _log("   手动装一次试试:")
        _log("     %s -m pip install -r %s" % (_venv_python(venv), req))
        _log("   仍然不行:删掉重来 `rm -rf %s` 后重启 wchat" % venv)
    raise SystemExit(1)


def _re_exec(venv):
    py = _venv_python(venv)
    if not _venv_ok(venv):
        return False
    _had = os.environ.get("WCHAT_BOOTSTRAPPED")
    os.environ["WCHAT_BOOTSTRAPPED"] = "1"
    argv = [py, os.path.abspath(sys.argv[0])] + sys.argv[1:]
    try:
        os.execv(py, argv)
    except OSError as e:
        if _had is None:
            os.environ.pop("WCHAT_BOOTSTRAPPED", None)
        else:
            os.environ["WCHAT_BOOTSTRAPPED"] = _had
        _log("⚠ venv 启动失败(%s),回退系统 Python" % e)
        return False


def _rm_venv(venv):
    """坏 venv 直接删掉重建。不试图修:半个损坏的 venv 比没有更难诊断。"""
    try:
        shutil.rmtree(venv, ignore_errors=True)
    except Exception:
        pass


def _pip_timeout():
    try:
        return int(os.environ.get("WCHAT_PIP_TIMEOUT") or 600)
    except ValueError:
        return 600


def _install(venv):
    """创建 venv 并安装依赖;调用方须已持有锁。成功返回 True,失败抛 SystemExit。"""
    py = _venv_python(venv)
    if not _venv_ok(venv):
        base = _base_python()
        _log("📦 首次运行:创建虚拟环境 %s …" % venv)
        try:
            r = subprocess.run([base, "-m", "venv", venv], timeout=_pip_timeout())
        except (OSError, subprocess.TimeoutExpired) as e:
            _fail("创建 venv 失败(%s)" % e, None)
            return False
        if r.returncode != 0 or not _venv_ok(venv):
            _fail("创建 venv 失败(基础解释器 %s 可能不可用)" % base, None)
            return False
    req = os.path.join(_repo_root(), "requirements.txt")
    _log("📦 安装依赖(仅首次)…")
    try:
        r = subprocess.run([py, "-m", "pip", "install", "-q", "-r", req],
                           timeout=_pip_timeout())
    except subprocess.TimeoutExpired:
        _fail("安装依赖超时(%ss)" % _pip_timeout(), venv)
        return False
    except OSError as e:
        _fail("跑不了 pip(%s)" % e, venv)
        return False
    if r.returncode != 0:
        _fail("依赖安装失败(pip rc=%s)" % r.returncode, venv)
        return False
    # 可选:文档转换(.docx/.pdf→Markdown,靠 markitdown)。**尽力而为** —— 装不上
    # (例如 aarch64 linux 没有 markitdown/onnxruntime wheel)不影响主功能,只是 read_file
    # 读文档时走"未启用"提示。故意**不**把它的结果纳入成败/marker:否则这些平台每次启动
    # 都会判"依赖不全"→删 venv 重建的死循环。
    _docreq = os.path.join(_repo_root(), "requirements-doc.txt")
    if os.path.isfile(_docreq):
        _log("📦 安装文档转换依赖(可选,装不上不影响主功能)…")
        try:
            subprocess.run([py, "-m", "pip", "install", "-q", "-r", _docreq],
                           timeout=_pip_timeout())
        except (subprocess.TimeoutExpired, OSError):
            pass
    try:
        with open(os.path.join(venv, _MARK), "w", encoding="utf-8") as f:
            f.write(_fingerprint())
    except OSError:
        pass
    return True


def _with_lock(fn):
    """拿锁执行 fn。**fn 自己的异常不许被当成"锁不可用"而重跑。**

    旧实现写的是 `except Exception: return fn()`,于是 pip 中途失败会在**无锁**
    状态下再跑一次(实测 fn 被调用 2 次);两个进程同时首启时第二次就绕过了串行化。
    这里把"锁机制不可用"和"fn 失败"彻底分开:前者退化成不加锁跑一次,后者原样抛出。
    """
    lock = _venv_dir() + ".lock"
    lf = None
    fcntl_mod = None
    try:
        os.makedirs(os.path.dirname(lock), exist_ok=True)
        import fcntl as fcntl_mod          # 非 POSIX 平台没有它
        lf = open(lock, "w")
        fcntl_mod.flock(lf, fcntl_mod.LOCK_EX)
    except Exception:
        # 锁机制不可用(无 fcntl / 目录不可写):退化为 + 只跑一次
        if lf is not None:
            try:
                lf.close()
            except Exception:
                pass
        lf = None
    try:
        return fn()
    finally:
        if lf is not None:
            try:
                fcntl_mod.flock(lf, fcntl_mod.LOCK_UN)
            except Exception:
                pass
            try:
                lf.close()
            except Exception:
                pass


def _switch_target():
    """版本门要 re-exec 到的解释器。

    优先**已就绪的 venv**(`~/.ct/venv`):它本身就是我们要的运行环境(版本达标 + 依赖
    齐全)。这样仓库直跑 `./wchat` 从系统 3.9 只需**一跳**就进 venv,而不是先跳到裸露的
    brew python、再被依赖检查二次换进 venv —— 白多一个解释器进程,而且日志写着"改用
    brew python"实际却跑 venv,看着像逻辑错(用户实测指出)。

    只有 venv 不在/不健康/marker 与当前 requirements 不符时,才退回 `_base_python()`
    (裸露但版本达标的解释器),交给后面的通用路径去建/重建 venv。
    `WCHAT_NO_VENV=1` 时一律走 base(测试用:要求"只用版本达标解释器、不碰 venv")。
    """
    if os.environ.get("WCHAT_NO_VENV") != "1":
        venv = _venv_dir()
        if _ready_any_py(venv):
            return _venv_python(venv)
    return _base_python()


def ensure_runtime():
    if os.environ.get("WCHAT_NO_BOOTSTRAP") == "1":
        return
    if os.environ.get("WCHAT_BOOTSTRAPPED") == "1":
        return
    # ① 版本先行:当前解释器低于 MIN_PYTHON 就不用它跑任何一个字节的业务代码,
    #    直接换一个合规的解释器 re-exec。这一步必须在依赖检查之前 —— 3.9 上
    #    "依赖齐全"和"能不能跑"是两件事,先按依赖判定会得到错误的结论。
    #
    #    ⚠ 换完解释器**不能把整个自举判定为完成**。旧实现换完就置
    #    WCHAT_BOOTSTRAPPED=1,于是新解释器进程在函数开头直接 return,连"依赖是否齐全"
    #    都不看。真实事故:开发机 PATH 上 python3=3.9(带全套依赖)、brew 的 python@3.12
    #    是裸的;`./wchat` 从 3.9 换到裸 3.12 后带着"没有 openai / textual"直接进
    #    业务代码 —— 首屏只打一行 🔁 后交互因缺依赖直接报错,无法进入。
    #    正确语义:换解释器只解决"版本";依赖/venv 仍必须在本进程里继续保证。用独立的
    #    WCHAT_PY_SWITCHED 只跳过"版本门"(否则 §7 这种把下限动态抬高的测试会把刚换好的
    #    进程又逼去换甚至 _fail),依赖检查与建 venv 留给下面的通用路径。
    if (os.environ.get("WCHAT_PY_SWITCHED") != "1"
            and not _py_ok(sys.version_info[:2])):
        _py = _switch_target()
        if _py and os.path.abspath(_py) != os.path.abspath(sys.executable or ""):
            os.environ["WCHAT_PY_SWITCHED"] = "1"
            _log("🔁 当前 Python %d.%d 低于要求(%d.%d),改用 %s"
                 % (sys.version_info[0], sys.version_info[1], MIN_PY[0], MIN_PY[1], _py))
            try:
                os.execv(_py, [_py, os.path.abspath(sys.argv[0])] + sys.argv[1:])
            except OSError as e:
                _fail("切换到 %s 失败(%s)" % (_py, e), None)
        else:
            _fail("需要 Python >= %d.%d,当前是 %d.%d"
                  % (MIN_PY[0], MIN_PY[1], sys.version_info[0], sys.version_info[1]), None)
    # 已在 venv 中 / 系统依赖齐全 -> 直跑
    if sys.prefix != getattr(sys, "base_prefix", sys.prefix):
        return
    if _deps_ok() and os.environ.get("WCHAT_BOOTSTRAP_FORCE") != "1":
        return
    # 逃生口:调用方已自行保证依赖(测试 / 用户自管环境),跳过建 venv。与
    # WCHAT_NO_BOOTSTRAP 的区别:后者连版本门都跳过;这里版本门照走,只跳过 venv。
    if os.environ.get("WCHAT_NO_VENV") == "1":
        return
    venv = _venv_dir()
    # marker 说好、但 venv 起不来 -> **不要 return**,落到下面重建。
    if _ready(venv) and _re_exec(venv):
        return

    def _do():
        if _ready(venv) and _re_exec(venv):     # 等锁期间别人已装好
            return
        if os.path.isdir(venv) and not _venv_ok(venv):
            _log("♻️ 虚拟环境已失效(多半是 Python 被升级),重建 %s" % venv)
            _rm_venv(venv)
        if _install(venv):
            _re_exec(venv)

    _with_lock(_do)


if __name__ == "__main__":
    ensure_runtime()