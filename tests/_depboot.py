#!/usr/bin/env python3
"""测试依赖自举:当前解释器缺 `openai` 时,换一个**能 import 它**的解释器重跑调用方。

## 为什么需要(2026-12 实测)

有一类闸门(`setup_test` 的连通性验证、`orchestrate_e2e` 的真实链路)在**主进程里**
`import wchat_py.cli/llm` 并真的走一遍 HTTP/SSE,那需要 `openai` SDK。而闸门平时用
裸 `python3` 跑(见 run_gates 的 `python3 tests/xxx.py`),很多机器上没装依赖;
产品实际跑在 `~/.ct/venv`(那里有)。

不处理的话,红的是"测试环境不完整",屏幕上却像产品 bug —— 本文件的存在就是为了
让这类红**要么绿、要么明说是环境问题**:

* 找到合规解释器 → `os.execv` 重跑自己(只可能发生一次,用环境变量防死循环);
* 一个都找不到 → 打一行**明确**的诊断,然后继续跑(断言会红,但原因在屏幕上)。

## 为什么不能改成 skip

"环境缺依赖就跳过这几条"等于把「配置向导真的能验证连通」「真实链路真的能跑通」
这两条断言**永久关掉**。本项目最反对的就是用跳过换绿灯 —— 那会让代码退化时没人知道。

## 用法

在 import 被测模块**之前**:

    import os, sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from _depboot import ensure_openai
    ensure_openai(__file__)

    from wchat_py import cli   # noqa: E402
"""
from __future__ import annotations

import os
import subprocess
import sys

_MARK = "_WCHAT_TEST_DEPBOOT"          # 防死循环:重跑只发生一次


def _candidates(repo_dir):
    """能试的解释器,按"最可能是产品那个"排序。

    `WCHAT_PYTHON` 放最前:CI 或别人机器上想显式指定时,不用改代码。
    仓库 `venv` 是开发环境常见的;`~/.ct/venv` 是产品 pip 装的(brew/deb 都在这)。
    """
    return [os.environ.get("WCHAT_PYTHON") or "",
            os.path.join(repo_dir, "venv", "bin", "python"),
            os.path.join(os.path.expanduser("~"), ".ct", "venv", "bin", "python")]


def ensure_modules(modules, script_path):
    """缺 `modules` 里任一模块就 re-exec 到**全都有**的解释器。`script_path` 传 `__file__`。

    `modules` 用 import 名(PIL 的包名就是 `PIL`,不是 Pillow)。
    为什么要支持多个:同一个闸门可能既要 openai 又要 Pillow,分开两次 re-exec 会打架。
    """
    if os.environ.get(_MARK) == "1":
        return                                  # 已经在重跑后的进程里
    missing = []
    for m in modules:
        try:
            __import__(m)
        except Exception:
            missing.append(m)
    if not missing:
        return                                  # 当前解释器够用

    repo = os.path.dirname(os.path.dirname(os.path.abspath(script_path)))
    _probe = "import " + ", ".join(modules)
    for exe in _candidates(repo):
        if not exe or not os.path.isfile(exe):
            continue
        try:
            r = subprocess.run([exe, "-c", _probe], capture_output=True, timeout=30)
        except Exception:
            continue
        if r.returncode == 0:
            os.environ[_MARK] = "1"
            os.execv(exe, [exe, os.path.abspath(script_path)] + sys.argv[1:])

    # 一个都没找到:说清楚是什么环境问题、怎么修,然后继续(断言会红)。
    sys.stderr.write(
        "  ⚠ 当前解释器(%s)缺 %s,也找不到全都有它们的候选"
        "(WCHAT_PYTHON / <repo>/venv/bin/python / ~/.ct/venv/bin/python)。\n"
        "    相关断言会红 —— 这是**环境**问题,不是产品缺陷。\n"
        "    修: pip install -r requirements.txt,或设 WCHAT_PYTHON 指向一个有它们的解释器。\n"
        % (sys.executable or "?", "/".join(missing)))


def ensure_openai(script_path):
    """缺 openai 就 re-exec(`ensure_modules` 的常用包装)。"""
    ensure_modules(["openai"], script_path)