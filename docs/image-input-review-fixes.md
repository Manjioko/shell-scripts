# 图片上传 / 输入框 review 修复方案

> 状态:**已完成**，本轮不发布版本、不改版本号。
> 范围:review TUI 输入框贴图/选文件/拖拽路径、非 TUI 占位解析、用户图片编码与会话挂载、
> 图片预算与回收、剪贴板临时文件生命周期、模型不收图时的降级。

## 一、修复清单

### P0-1 忙碌时排队消息绕过占位解析(图片/文件丢失)
- 问题:TUI `_handle_line_text` 在 busy 时把原始文本直接放入 `_pending`;
  `orchestrate` 小轮边界直接拼成 user 消息,`parse_placeholders` 从未运行。
- 修复:TUI `_drain_pending()` 消费时调用 `repl.prepare_user_input()` 返回结构化
  `{text, images, warnings}`; `session.orchestrate` 支持 dict pending,调用统一
  `_attach_user_images()` 挂图片并展示警告。纯文本 pending 仍保持字符串旧契约。

### P0-2 不存在/损坏图片被当合法 `image_url` 发出
- 问题:`img.load_data_url()` 失败返回原路径字符串,`session.orchestrate()` 直接注册,
  请求体出现 `image_url.url = /本地路径`;坏图裸字节也被发出。
- 修复:
  - `img.load_image()` 统一验证/加载/缩放/编码:失败返回 `{url: None, error: ...}`;
    支持 Pillow 严格解码、EXIF 转正、JPEG 保持 JPEG、透明 PNG 保留 RGBA、
    字节上限与降档阶梯;无 Pillow 时 sips 兜底,再退化为文件头校验(拒绝乱码/假图)。
  - 会话层遇到失败图跳过 + 弹出警告 + 消息中附失败注记,绝不注册非法 ref。
  - `load_data_url()` 兼容旧接口,失败返回 `(None, "", 0, 0)`。

### P0-3 非法占位行原样漏给模型
- 修复:新增 `parse_placeholders_full()`:非法图片/文件占位一律消费并产出警告,
  不把 `📋 [图片] ...` 原文发给模型;只剥行尾零宽标记,不再全行删零宽/通用 strip。

### P0-4 用户图片缺路径 caption,回收后无法重读
- 修复:用户图片消息补回 `用户粘贴的图片: <path>（...不要重复调用 read_image；
  看不到时再调用本工具重看）`;既保留重看抓手又避免“当前一定看得到”的假陈述。

### P0-5 纯图片消息产生空 text 部件
- 修复:`request.expand_refs()` 仅在文本非空时追加 `{"type":"text",...}`;
  纯图消息只出 `image_url` 部件。

### P0-6 模型不支持图片时无降级
- 修复:`session.orchestrate()` 在请求错误命中 `img.reject_wording()` 且有活图时:
  标记 `session.vision_disabled=True`、收回全部活图、打印提示并自动重试一次不带图请求;
  后续本会话新图片直接跳过并明确提示。

### P0-7 剪贴板临时图片永久堆积
- 修复:`clipimg` 增加 `session_clip_dir()`(按 pid 隔离)、`prune_old_clip_dirs()`
  (启动清理 >7 天陈旧目录/文件)、`cleanup_session_clip()`(退出 TUI 删除本会话目录);
  TUI 启动剪贴板改写入会话目录,`run_tui` 退出清理。

### P0-8 拖拽/粘贴文件路径不转附件
- 修复:`repl.paste_file_paths()` 识别现存绝对文件路径(单/多文件、引号、file://、WSL 盘符);
  TUI `_on_paste` 命中路径时插入 `_file_placeholder()` 占位(图片/文本/跳过),不再只留纯文本。

### P1 体验与边界
- 用户图片批量挂载增加硬预算检查(`IMG_LIVE_HARD_TOKENS`、`IMG_LIVE_MAX_BYTES`
  总量),超出跳过并警告,避免一次贴很多图打爆当前请求;
- `-img <path>` 元命令校验文件存在与图片扩展名,合法才登记授权与 `input_images`;
- TUI 粘贴失败不再只响铃,内容区给出“未检测到剪贴板图片/可拖入或点＋”提示;
- 多行粘贴侧表 `_pastes` 提交后清空,避免大段粘贴全文长期驻留内存;
- Wayland 剪贴板取不到时回退 X11 `xclip`。

## 二、测试与验收

新增 `tests/image_input_review_fixes_test.py`(26 条,追加为闸门 `图片输入修复`):
坏图/不存在图校验、坏占位告警与不泄漏、用户图片 caption/路径/条件指引、纯图无空 text、
pending 图片附件、模型拒图自动重试与 `vision_disabled`、拖拽路径识别、剪贴板目录隔离与
清理、`-img` 校验。
同步在 `tests/tui_test.py` 增加“粘贴现存图片路径 → 图片占位”回归。

---

## 三、验收记录(2026-12-23)

- 新增 `tests/image_input_review_fixes_test.py`(26 条),追加闸门 `图片输入修复`:**26/26 通过**。
- 相关回归:`tui_test.py` 400/400(含新增“粘贴现存图片路径 → 图片占位”断言)、
  `repl_test.py` 49/49、`session_test.py` 140/140、`py_img_lifecycle_test.py` 49/49、
  `docread_test.py` 21/21、`py_request_test.sh` 30/30。
- 全量:`FLASH_MODEL=deepseek-chat bash tests/run_gates.sh` →
  `GATES run=100 pass=100 fail=0 skip=1`。
- 未改版本号、未发版、未推送；改动仅本地提交。
