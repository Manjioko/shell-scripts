---
name: wechat-miniprogram-devtools
description: 当前项目是微信小程序/小游戏,或要驱动微信开发者工具(wechatide)时读:沙箱禁跑、登录门禁、异步任务不许重发、scene 路由。
---

# 微信开发者工具(wechatide)总则

**触发条件**:项目里有 `project.config.json`、或用户提到小程序/小游戏、微信开发者工具、模拟器、
预览上传、`wechatide`。也适用于"能不能操作模拟器点一下"这类请求。

本文件只钉**会致命的几条**;细节在子技能里(见路由表)。

## 铁律(每条都对应一次真实失败)

1. **禁止在沙箱里跑 `wechatide`**。它要连本机桌面 app,沙箱必失败。要非沙箱 shell,**别反复重试**。
2. **会话第一次用它前必须先查状态**,不许直接调业务工具:
   `wechatide -c wchat check_wechatide_status --skill-version <版本>`
   `<版本>` 读 skill 包 `skill.yaml` 的 `version` 字段,**不要硬编码**(会随工具升级漂)。
3. **只有同时满足才能继续**:`versionRelation` ∈ {`equal`,`agent_ahead`} 且 `loginExpired: false`。
   无 `openid` = 未登录 → `login` 让用户扫码后**复查**,复查通过前不许干别的。
4. **`tokenRequired: true` → 问用户**(「设置 → 安全」复制 MCP 配置取 `--token`)。禁止猜、禁止翻本机找 token。
5. **`pending + taskId` 一律不许重发原操作**,先 `polling_task_result` 查旧 taskId。
   例外:`login`/`wechatide auth` 可主动轮询;上传/云写/删除**只能提醒用户去工具里点确认**。
6. **`-c` 的 clientName 整会话固定 `wchat`**,与首次授权弹窗一致。中途改 = 重新弹窗 + 多一个连接。
7. **工具名不许编**。先 `wechatide <toolName> -h` 或查 tools 索引,参数以 `--help` 为准。
8. **失败原样抛出**。`PROJECT_PATH_NOT_FOUND` / `APPID_ERROR` 不要去"猜测性修复"。

## 两条调用路径,别混

| 场景 | 怎么调 |
|---|---|
| 装了 MCP(server 名 `wechat-devtools`) | `mcp_call(server="wechat-devtools", tool=…, args=…)` |
| 没装 MCP | `run_shell_command` 跑 `wechatide -c wchat <tool> [flags]` |

**同一会话只用一条路**。MCP 与 CLI 各建连接,混用 = 多一份授权 + 多一个常驻进程。

## 开窗前必查 `project.config.json`

`appid` 必须**存在、非空、且不等于 `"touristappid"`**。不满足先 `get_user_appids` 拿可用 AppID
补全配置**再**开窗;直接开窗只会得到 `APPID_ERROR`。

## 路由

⚠ **下表「读」列那 9 个是「微信开发者工具官方技能包」里的,不是 wchat 自带的。**
没装时 `read_skill` 报「技能不存在」不是坏了,是可选件没装 —— 那就用「直接调」列,别猜子技能内容。

| 意图 | 读(有装时) | 直接调(没装时) |
|---|---|---|
| 开/关窗口、登录、AppID | `initializer` | `open_project_window` / `login` / `get_user_appids` / `automation_runtime_info` |
| 点击/输入/滚动/断言 | `automator` | `automation_element_action` / `automation_page_action` / `automation_navigate` |
| console/network/截图/诊断 | `debugger` | `get_simulator_console` / `get_simulator_network` / `simulator_screenshot` / `automation_wx_api` |
| 编译/build npm/刷新 | `compiler` | `simulator_open_page` / `build_npm` / `simulator_refresh` / `compile_wxml` |
| 预览/二维码/上传 | `previewer` | `auto_preview` / `create_preview_qrcode` / `upload` |
| 项目列表/导入/片段 | `project-manager` | `project_list` / `project_import` / `project_remove` |
| 改 `project.config.json` | `project-config` | 直接读写该文件(不调 MCP) |
| 云环境/函数/数据库/存储 | `cloudbase-operator` | `cloud_env_list` / `cloud_fn_*` / `cloud_db_*` / `cloud_query_storage` |
| 下载/安装/更新工具 | `installer` | 官方下载页;不要猜链接 |

装子技能(可选,**装完必须重开会话**):`wechatide` 会打印 skill 目录,交给
`wchat skills add <该目录> --all`;或用官方 zip 直链(含 Electron 版本,升级后会变):
`wchat skills add https://devtools.wxqcloud.qq.com.cn/WechatWebDev/nightly/electron-<版本>/wechatide-skill-<版本>.zip --all`

## 操作模拟器最容易白跑的三件事

1. **菜单类页面拿不到定位就是全白**,先 mock 再进页面:
   `automation_wx_api(action=mock, method=getLocation, functionDeclaration=(o)=>{const l={latitude:31.2304,longitude:121.4737,speed:0,accuracy:30};o&&o.success&&o.success(l);return l;})`
2. **构建在跑时别开窗**:`uni-build --watch` 会清空 `dist/`,此时开窗报 `PROJECT_CONFIG_JSON_ERROR`。
   等构建结束再开,别反复重试。
3. **`querySelector` 不跨自定义组件**(组件内 `.goods-item` 之类会 `no such element`)。
   要用 `automation_evaluate` 反射页面 `$vm` 调方法,别在 selector 上反复试。

**多目标时先解 blocker 再移交**,移交带上:`nextScene` / `project`(绝对路径) /
`confirmed`(已登录?窗口已开?appid?) / `blocker` / `pendingTask`。
下一场景**不要**重复 `check_wechatide_status`,也**不要**无故 `open_project_window`。

## 写操作的刹车

`upload`、`cloud_fn_deploy`、`cloud_db_write_*`、`cloud_manage_storage`(delete)都是**对外可见或不可逆**的:
- 先确认目标环境(测试/正式),把环境名念给用户听;
- `-auto` 无人值守时这些**必须点名授权**才做,不点名只做只读部分;
- 装依赖/装包走 `H14` 口径,不要替用户自动装。

## 不适用

- 通用编码辅助、与小程序无关的桌面自动化 —— 别套本技能。
- 地图组件 / 腾讯位置服务 API 由外部技能覆盖,本包不处理。
- **不要**每个业务会话开头都跑安装检查;只有首次安装或 `wechatide` 调不动时才做安装诊断。

