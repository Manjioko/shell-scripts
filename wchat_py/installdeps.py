#!/usr/bin/env python3
"""wchat 依赖安装脚本(对应原 setup.sh)。

检测平台(macOS/Linux/WSL2),安装缺失组件;已装的跳过。
用法: python3 setup.py
"""
import os
import platform
import shutil
import subprocess
import sys
import time

# 直接 `python3 wchat_py/installdeps.py` 跑时,sys.path[0] 是 wchat_py/ 目录,
# `import wchat_py.bootstrap` 会失败 → _venv_python() 静默退回系统 python(而 Debian/Ubuntu
# 的系统 python 是 externally-managed,PEP 668 直接拒装)。把仓库根插进 sys.path 才能
# 认出 wchat 实际运行的 venv(~/.ct/venv),把字幕依赖装对地方。
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)


def step(s):
    print("\033[2m│\033[0m %s" % s)


def ok(s):
    print("\033[2m│\033[0m ✅ %s" % s)


def warn(s):
    print("\033[2m│\033[0m ⚠️  %s" % s)


def fail(s):
    print("\033[2m│\033[0m ❌ %s" % s)


def have(x):
    return shutil.which(x) is not None


def run(argv):
    try:
        return subprocess.run(argv, capture_output=True, text=True).returncode
    except OSError:
        return 127


def run_stream(argv):
    """跑命令并**逐行实时转发**输出(让 pip 的下载进度可见)。返回 rc。"""
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, bufsize=1)
    except OSError:
        return 127
    try:
        for line in iter(p.stdout.readline, ""):
            line = line.rstrip("\n")
            if line.strip():
                sys.stdout.write("\033[2m│ %s\033[0m\n" % line)
                sys.stdout.flush()
    finally:
        try:
            p.stdout.close()
        except Exception:
            pass
    return p.wait()


def detect_os():
    if platform.system() == "Darwin":
        return "macos"
    if os.environ.get("WSL_DISTRO_NAME"):
        return "wsl"
    try:
        with open("/proc/version", encoding="utf-8", errors="replace") as f:
            if "microsoft" in f.read().lower():
                return "wsl"
    except OSError:
        pass
    return "linux"


def pip_install(*pkgs):
    for extra in ([], ["--user"], ["--user", "--break-system-packages"]):
        if run([sys.executable, "-m", "pip", "install"] + extra + list(pkgs)) == 0:
            return True
    return False


def install_bin(names, os_name):
    if os_name == "macos":
        return run(["brew", "install"] + names) == 0
    if have("apt-get"):
        return run(["sudo", "apt-get", "install", "-y"] + names) == 0
    if have("dnf"):
        return run(["sudo", "dnf", "install", "-y"] + names) == 0
    return False


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _model_ready(model_dir, size):
    """该档位的模型权重是否已在缓存里(model.bin 存在)。"""
    base = os.path.join(model_dir, "models--Systran--faster-whisper-" + size, "snapshots")
    if not os.path.isdir(base):
        return False
    for d in os.listdir(base):
        p = os.path.join(base, d)
        if os.path.isfile(os.path.join(p, "model.bin")):
            return True
    return False


def _dir_size(path):
    """目录实际占用字节(跳过符号链接,避免 blobs/snapshots 双算)。"""
    tot = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            p = os.path.join(root, f)
            if os.path.islink(p):
                continue
            try:
                tot += os.path.getsize(p)
            except OSError:
                pass
    return tot


class _Progress:
    """单行进度条(tty 下 \\r 原地刷新;非 tty 每 10% 打一行,不刷屏)。"""

    def __init__(self, total, label):
        self.total = total
        self.label = label
        self.t0 = time.time()
        self.last = -1
        self.tty = sys.stdout.isatty()

    def update(self, cur):
        if self.total > 0:
            pct = min(100.0, cur * 100.0 / self.total)
        else:
            pct = 0.0
        if not self.tty:
            step = int(pct // 10) * 10
            if step > self.last and step < 100:
                self.last = step
                sys.stdout.write("│ %s %d%%(%.1f MB)\n" % (self.label, step, cur / 1048576.0))
                sys.stdout.flush()
            return
        w = 24
        fill = int(w * pct / 100)
        bar = "█" * fill + "░" * (w - fill)
        el = max(0.001, time.time() - self.t0)
        spd = cur / el / 1048576.0
        if self.total > 0:
            msg = ("\r\033[2m│ %s \033[0m%s \033[2m%5.1f%%  %.1f/%.1f MB  %.1f MB/s\033[0m"
                   % (self.label, bar, pct, cur / 1048576.0, self.total / 1048576.0, spd))
        else:
            msg = ("\r\033[2m│ %s \033[0m%s \033[2m%.1f MB  %.1f MB/s\033[0m"
                   % (self.label, bar, cur / 1048576.0, spd))
        sys.stdout.write(msg)
        sys.stdout.flush()

    def done(self, cur=None, success=True):
        if cur is None:
            cur = self.total
        if self.tty:
            if success:
                self.total = self.total or cur
                self.update(max(cur, self.total))
            else:
                self.update(cur)
            sys.stdout.write("\n")
            sys.stdout.flush()
        else:
            sys.stdout.write("│ %s %s(%.1f MB)\n"
                             % (self.label, "完成" if success else "中断", cur / 1048576.0))
            sys.stdout.flush()


def _venv_python():
    """字幕依赖必须装进 wchat **实际运行**的 venv(~/.ct/venv)。

    为什么不能用 sys.executable:用户可能从系统 python3 起 `./wchat`,bootstrap 会 re-exec
    到 ~/.ct/venv;若照旧装到 sys.executable,wchat 的 `find_spec("faster_whisper")` 找不到
    —— 表现为"装成功了却仍提示缺依赖"。所以优先用 bootstrap 认的那个 venv 解释器。

    返回 (解释器路径, 是否真的是 venv)。不是 venv 时调用方要提示"先跑一次 ./wchat"。
    """
    try:
        from wchat_py.bootstrap import _venv_dir
        v = _venv_dir()
        py = os.path.join(v, "bin", "python")
        if os.path.isfile(py) and os.access(py, os.X_OK):
            return py, True
    except Exception:
        pass
    return sys.executable, False


def _subtitle_model_dir():
    d = os.environ.get("SUBTITLE_MODEL_DIR")
    if not d:
        ct = os.environ.get("CT_HOME") or os.path.join(os.environ.get("HOME") or "", ".ct")
        d = os.path.join(ct, "asr", "models")
    return os.path.expanduser(d)


def install_subtitle(model=""):
    """装字幕 wheel(可选)到 wchat venv;给 model 时顺带下模型。返回 rc。"""
    rc = 0
    py, is_venv = _venv_python()
    step("字幕依赖 → 安装到 %s" % py)
    if not is_venv:
        warn("没找到 wchat 的 venv(%s)。系统 Python 通常禁止 pip 直接装(PEP 668)。"
             "建议先运行一次 `./wchat`(会自动建 ~/.ct/venv),再执行本命令。"
             % _subtitle_model_dir())
    # 已装则跳过(避免每次都跑一遍 pip)
    if run([py, "-c", "import importlib.util,sys;"
                     "sys.exit(0 if importlib.util.find_spec('faster_whisper') else 1)"]) == 0:
        ok("faster-whisper 已就绪(跳过安装)")
    else:
        req = os.path.join(_repo_root(), "requirements-subtitle.txt")
        args = [py, "-m", "pip", "install", "--progress-bar", "on"]
        args += ["-r", req] if os.path.isfile(req) else ["faster-whisper>=1.0,<2"]
        step("安装 faster-whisper(含依赖,约 200-300 MB,请稍候)…")
        if run_stream(args) == 0:
            ok("faster-whisper 已就绪")
        else:
            fail("安装失败:请手动执行 %s -m pip install -r %s" % (py, req))
            rc = 1
    if rc == 0 and model:
        rc = max(rc, download_model(py, model))
    if rc == 0:
        ok("字幕能力已启用%s" % ("" if not model else "(模型档位 %s)" % model))
    if not model:
        step("提示:模型未下载。要现在下就加 `--model small`(约 465MB);"
             "首次转字幕时工具也会提示下载,不会静默下。")
    return rc


def download_model(py, size):
    """把 faster-whisper 的模型权重下到 SUBTITLE_MODEL_DIR,带进度条。"""
    repo = "Systran/faster-whisper-" + size
    model_dir = _subtitle_model_dir()
    try:
        os.makedirs(model_dir, exist_ok=True)
    except OSError as e:
        fail("无法创建模型目录 %s: %s" % (model_dir, e))
        return 1
    if _model_ready(model_dir, size):
        ok("模型 %s 已存在,跳过下载(%s)" % (size, model_dir))
        return 0
    step("下载模型 %s → %s" % (size, model_dir))
    # ① 先问总字节(用于百分比);失败就退化成"只显示已下载量"
    total = 0
    tcode = ("import sys\n"
             "from huggingface_hub import HfApi\n"
             "try:\n"
             "    info = HfApi().model_info(sys.argv[1], files_metadata=True)\n"
             "    print(sum((f.size or 0) for f in info.siblings))\n"
             "except Exception:\n"
             "    print(0)\n")
    try:
        r = subprocess.run([py, "-c", tcode, repo], capture_output=True, text=True, timeout=60)
        total = int((r.stdout or "0").strip().splitlines()[-1] or 0) if r.returncode == 0 else 0
    except Exception:
        total = 0
    # ② 起下载子进程(禁用它自带的每文件 tqdm,避免和我们的进度条打架)
    dcode = ("import sys\n"
             "from huggingface_hub import snapshot_download\n"
             "snapshot_download(sys.argv[1], cache_dir=sys.argv[2], max_workers=4)\n")
    env = dict(os.environ)
    env["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
    env.setdefault("HF_HUB_ENABLE_HF_TRANSFER", "0")
    watch = os.path.join(model_dir, "models--Systran--faster-whisper-" + size)
    prog = _Progress(total, "下载模型 %s" % size)
    try:
        p = subprocess.Popen([py, "-c", dcode, repo, model_dir],
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             text=True, env=env)
    except OSError as e:
        fail("启动下载失败: %s" % e)
        return 1
    errbuf = []
    import threading

    def _drain():
        try:
            for ln in iter(p.stderr.readline, ""):
                errbuf.append(ln)
                if len(errbuf) > 40:
                    errbuf.pop(0)
        except Exception:
            pass

    th = threading.Thread(target=_drain, daemon=True)
    th.start()
    try:
        while p.poll() is None:
            prog.update(_dir_size(watch))
            time.sleep(0.4)
    except KeyboardInterrupt:
        p.terminate()
        sys.stdout.write("\n")
        fail("已取消下载")
        return 130
    rc = p.wait()
    th.join(timeout=2)
    cur = _dir_size(watch)
    prog.done(cur, success=(rc == 0))
    if rc == 0 and _model_ready(model_dir, size):
        ok("模型 %s 已下载" % size)
        return 0
    tail = ("".join(errbuf)).strip()[-400:]
    fail("模型下载失败(rc=%s): %s\n    请手动执行:%s -c \"from huggingface_hub import "
         "snapshot_download; snapshot_download('%s', cache_dir='%s')\""
         % (rc, tail or "未知错误", py, repo, model_dir))
    return 1


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--subtitle" in argv:
        model = ""
        if "--model" in argv:
            i = argv.index("--model")
            if i + 1 < len(argv):
                model = argv[i + 1]
        return install_subtitle(model)
    rc = 0
    o = detect_os()
    step("平台: %s · python3: %s" % (o, sys.executable))
    if sys.version_info < (3, 10):
        fail("需要 Python 3.10+,当前 %s" % sys.version.split()[0]); return 1

    # Python 组件(TUI / markdown / 图片缩放 / 图片预览)
    if run([sys.executable, "-c", "import textual, rich, PIL, textual_image"]) == 0:
        ok("textual + rich + pillow + textual-image 已就绪")
    else:
        step("pip install --user textual rich pillow textual-image")
        if pip_install("textual", "rich", "pillow", "textual-image"):
            ok("Python 组件安装完成")
        else:
            fail("安装失败:请手动执行 pip3 install --user textual rich pillow textual-image"); rc = 1

    # 外部命令:git 用于回滚点/版本信息;npx 仅 MCP 需要(可选)
    for cmd, why in (("git", "回滚点/版本信息"), ("npx", "MCP(可选)")):
        if have(cmd):
            ok("%s 已就绪(%s)" % (cmd, why))
        else:
            warn("未找到 %s(%s,缺它只影响对应功能)" % (cmd, why))

    # 旧外部渲染/处理工具:Python 版已不依赖,仅在跑 tests/legacy 时需要
    for cmd in ("jq", "curl", "w3m", "ffmpeg"):
        if have(cmd):
            ok("%s 存在(仅测试/兼容用,产品不再依赖)" % cmd)
        else:
            warn("%s 未安装(产品不需要;仅 tests/ 的旧基线可能用到)" % cmd)

    if rc == 0:
        ok("全部就绪。运行: ./wchat -h")
    return rc


if __name__ == "__main__":
    sys.exit(main())