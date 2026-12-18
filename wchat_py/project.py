#!/usr/bin/env python3
"""project —— 项目归属的单一真源(memory / project skills 共用)。

项目不是"当前目录":在子目录里开会话、或者从子目录启动,也应该落到同一个项目。
口径与 Claude Code 对齐:**最近的 git 仓库根**;不在任何仓库里才退回工作根本身。
`project_key()` 带 basename + sha1 前缀:既方便人一眼认出,又避免同名仓库撞键。

## 为什么单独抽一个模块

memory 先有了这段逻辑(`memory._project_root` / `memory.project_key`)。项目级技能
需要同一把钥匙;如果复制一份,将来一处改"git 根"、另一处没改,就会出现
"记忆归到 A、项目技能归到 B"的静默分裂。memory 保留原函数名作为薄包装,
现有调用与测试无需改动。
"""
from __future__ import annotations

import hashlib
import os
import re


def work_root():
    """工作根。与硬墙/回滚点同一个来源(`WORK_ROOT`),不另立一套。"""
    return os.path.realpath(os.environ.get("WORK_ROOT") or os.getcwd())


def project_root(root=None):
    """项目根:最近的 git 仓库根;不在仓库里就用工作根本身。

    往上找 git 根的理由:否则 `cd 子目录` 开一次会话就"项目上下文全丢了" ——
    而人经常就在子目录里开工。找不到 `.git` 就老实用工作根,不猜。
    """
    r = os.path.realpath(root or work_root())
    cur = r
    for _ in range(64):
        if os.path.exists(os.path.join(cur, ".git")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return r


def in_git_project(root=None):
    """当前工作根是否落在一个 git 仓库里(用于 `/skill` 的默认作用域判断)。"""
    return os.path.exists(os.path.join(project_root(root), ".git"))


def project_key(root=None):
    """项目键 = `<basename>-<sha1(项目根真实路径)[:8]>`。

    为什么带哈希:两个都叫 `src` 的项目必须分开(按名字分绝对会撞),而路径本身太长
    不适合当目录名。为什么还留 basename:人在 `~/.ct/` 下能一眼认出是哪个项目。
    """
    r = project_root(root)
    h = hashlib.sha1(r.encode("utf-8")).hexdigest()[:8]
    base = os.path.basename(r.rstrip("/")) or "root"
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip("-")[:40] or "root"
    return "%s-%s" % (base, h)
