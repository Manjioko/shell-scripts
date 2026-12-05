---
name: wechat-miniprogram-devtools
description: 当前项目是微信小程序/小游戏,或要驱动微信开发者工具(wechatide)时读:沙箱禁跑、登录门禁、异步任务不许重发、scene 路由。
---

# 微信开发者工具(wechatide)总则

**触发条件**:当前项目里有 `project.config.json`、或用户提到小程序/小游戏、微信开发者工具、
模拟器、预览上传、`wechatide`。也适用于"能不能操作模拟器点一下"这类请求。

**这是总则,不是全部**。具体场景的细节在各自的技能里(见下方路由表),本文件只钉**会致命的几条**。

## 铁律(每条都对应一次真实失败)

1. **禁止在沙箱里跑 `wechatide`**。它要连本机桌面 app,沙箱下必然失败。被沙箱限制时
   向用户说明并要非沙箱 shell,**不要反复重试**。
2. **会话第一次要用 `wechatide` 前,必须先查状态**,不许直接调业务工具:
   ```bash
   wechatide -c wchat check_wechatide_status --skill-version <版本>
   ```
   `<版本>` 读当前 skill 包 `skill.yaml` 的 `version` 字段,**不要硬编码**(它会随工具升级漂)。
3. **只有同时满足才能继续**:`versionRelation` ∈ {`equal`,`agent_ahead`} 且 `loginExpired: false`。
   无 `openid` = 未登录 → 走 `login` 让用户扫码,再复查,**复查通过前不许干别的**。
4. **`tokenRequired: true` → 问用户**("设置 → 安全"里复制 MCP 配置取 `--token`)。
   禁止猜、禁止翻本机找 token 文件。
5. **`pending + taskId` 一律不许直接重发原操作**。先 `polling_task_result` 查旧 taskId。
   例外:`login` / `wechatide auth` 可以主动轮询(会阻塞后续);上传/云写/删除这类
   **只能提醒用户在开发者工具里点确认,不要自己轮询**。
6. **`-c` 的 clientName 整个会话固定为 `wchat`**,与首次授权弹窗一致。中途改 = 重新弹窗 + 多一个连接。
7. **工具名不许编**。先 `wechatide <toolName> -h` 或查 tools 索引,参数以 `--help` 为准。
8. **失败原样抛出**。`PROJECT_PATH_NOT_FOUND` / `APPID_ERROR` 这类错误不要去"猜测性修复"。

## 两条调用路径,别混

| 场景 | 怎么调 |
|---|---|
| 装了 MCP(server 名 `wechat-devtools`) | `mcp_call(server="wechat-devtools", tool=…, args=…)` |
| 没装 MCP | `run_shell_command` 跑 `wechatide -c wchat <tool> [flags]` |

**同一个会话里只用一条路**。MCP 与 CLI 各自会建连接,混用等于多一份授权与多一个常驻进程
(本项目的 chrome MCP 就栽在这上面:每多一个连接就多一个抢锁的实例)。

## 开窗前必查 `project.config.json`

`appid` 必须**存在、非空、且不等于 `"touristappid"`**。不满足时先
`wechatide -c wchat get_user_appids` 拿可用 AppID,补全配置,**再**开窗。
直接开窗只会得到 `APPID_ERROR`。

## 路由(按当前主目标进一个,别跨场景混用原子工具)

| 用户意图 | 去读 |
|---|---|
| 打开/关闭项目窗口、登录、AppID、运行时上下文 | `initializer` |
| 点击/输入/滚动/断言/自动化脚本 | `automator` |
| console、network、截图取证、运行时诊断 | `debugger` |
| 编译、单文件编译、构建 npm、刷新模拟器 | `compiler` |
| 预览、二维码、上传体验版 | `previewer` |
| 项目列表、导入、代码片段 | `project-manager` |
| 改 `project.config.json`(不调 MCP) | `project-config` |
| 云环境、云函数、云数据库、云存储 | `cloudbase-operator` |
| 下载/安装/更新开发者工具 | `installer` |

**多目标时先解 blocker,再移交**。移交时把这几项写进回复(别丢):
`nextScene` / `project`(绝对路径) / `confirmed`(已登录?窗口已开?appid?) / `blocker` / `pendingTask`。
下一场景**不要**重复 `check_wechatide_status`,也**不要**无故 `open_project_window`。

## 写操作的刹车(本 harness 特有)

`upload`(发体验版)、`cloud_fn_deploy`、`cloud_db_write_*`、`cloud_manage_storage`(delete)
都是**对外可见或不可逆**的。动手前:
- 先确认目标环境(测试/正式),把环境名念给用户听;
- `-auto` 无人值守模式下这些**必须点名授权**才做;不点名就只做只读部分;
- 装依赖/装包走 `H14` 口径,不要替用户自动装。

## 不适用

- 通用编码辅助、与小程序无关的桌面自动化 —— 别套本技能。
- 地图组件 / 腾讯位置服务 API 由外部技能覆盖,本包不处理。
- **不要**每个业务会话开头都跑安装检查;只有首次安装/`wechatide` 调不动时才做安装诊断。

