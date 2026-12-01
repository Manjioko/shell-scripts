# 字幕工具(音频转字幕)方案

> 状态:v1。目标是把"把一段音频变成 SRT/VTT/TXT 字幕"做成 wchat 的**独立工具** `audio_to_subtitle`,
> 与 `text_to_speech` **零耦合**:语音归语音、字幕归字幕,由模型自主编排。
> 本文是实现的**唯一依据**。

## 1. 目标与范围

- **形态**:一个新工具 `audio_to_subtitle`(模型自主调用),不是技能、不与 TTS 合并。
- **v1 只做**:
  - 输入 **wav**(TTS 产物就是 24k/mono/s16le wav;别的格式 v1 不做);
  - **两种模式**,由 `text` 有无隐式决定:
    - **对齐模式**(给了 `text`):文字 = 原稿逐字,时间来自语音(字符级对齐);
    - **转写模式**(没给 `text`):纯 ASR 识别,按句段输出;
  - 输出 `srt` / `vtt` / `txt`;
  - 断条规则 `split=punctuation|sentence|none`,可选去标点、单条字数上限、条间空档。
- **v1 不做**:mp3/其它格式、`ass`、批量目录、说话人分离、时间轴手工微调界面。

## 2. 为什么是"独立工具"而不是 skill / 不并进 TTS

- **工具 vs 技能**(见 `~/.ct/skills/wchat-skill-writing` 的口诀"能被忘记读影响的后果有多大"):
  字幕是**确定性 + 重计算 + 必须每次生效**的能力,漏了就等于没这功能 ⇒ 必须是工具(schema 常驻),
  不能是"模型可能不读"的软知识技能。技能也无法被 `text_to_speech` 调用,共用引擎不成立。
- **不与 TTS 合并**(用户定调):两者独立,模型可按需组合
  —— 先 `text_to_speech` 拿 wav,再 `audio_to_subtitle` 传 `audio_path`(+原稿);或直接对既有音频出字幕。
  `text_to_speech` 的契约**一个字节都不改**。
- 唯一共享的是**纯逻辑模块** `subtitle.py`(分句/时间码/序列化),不是"工具调工具"。

## 3. 依赖策略:安装期零代价,使用期按需

> 用户明确要求:字幕的依赖不能拖慢首次安装(small 档模型约 465MB)。

规则:**字幕依赖不挂任何自动安装路径。**

- **不进 `requirements.txt`**(基础依赖,首启建 venv 会装);
- **不进 `requirements-doc.txt`**(那是 `bootstrap._install()` 首启**自动**尽力装的 —— 正是要避免的);
- 只有用户**显式**执行安装命令时才装。

### 安装入口(唯一)

```bash
python3 wchat_py/installdeps.py --subtitle              # 只装 Python 轮子(faster-whisper 及依赖)
python3 wchat_py/installdeps.py --subtitle --model small # 顺带下模型(约 465MB,带进度条)
```

> 两处都会显示进度:`--subtitle` 时 pip 输出实时转发(逐行);`--model` 时模型下载显示单行进度条
> (`下载模型 small ██████░░░░ 62.3%  290.1/465.0 MB  8.4 MB/s`;非 tty 终端每 10% 打一行,不刷屏)。
> 模型已存在则跳过下载(幂等)。

为什么是 `installdeps.py` 而不是 `setup.py`:
- 顶层 `setup.py` 在本项目**已被删除**(`README.md`:已收进包内;`tests/layout_test.py` 把顶层
  `setup.py` 列为 STRAY,加了会红)。`wchat_py/setup.py` 是**配置填写**,不是装依赖。
- 现行依赖安装入口就是 `installdeps.py`。

**两个关键实现螺丝**:
1. **必须装进 `~/.ct/venv`**:wchat 实际跑在 `bootstrap._venv_dir()`(默认 `~/.ct/venv`)。若用
   `sys.executable` 安装,在"系统 python3 起 `./wchat`"的场景会装错地方,wchat `find_spec` 不到。
2. **命令形状避开 H14 安装硬墙**:`docs/auto-mode.md` 的 H14 拦"段首是 pip/brew… 且出现 install"。
   `python3 wchat_py/installdeps.py --subtitle` 段首是 `python3`、正文无 `install` ⇒ 不命中 H14,
   **模型可以代为执行**。

### 三级提醒(工具内,绝不自动装/自动下)

| 缺失 | 工具返回(要求模型转述给用户) |
|---|---|
| 未装 wheel(`find_spec("faster_whisper")` 为空) | 字幕能力未启用;执行 `python3 wchat_py/installdeps.py --subtitle` |
| 已装 wheel、模型未就绪 | 模型未就绪;执行 `python3 wchat_py/installdeps.py --subtitle --model <档位>` |
| 非 wav 输入 | v1 只支持 wav;请提供 wav(TTS 产物即 wav) |

**工具调用内部永不下载模型**(否则一次普通会话莫名卡几分钟像死机)。

### 已知边界(明说,不隐藏)

- 若 `requirements.txt` 变动导致 `~/.ct/venv` **重建**,字幕 wheel 会丢,需重跑 `--subtitle`。
  这是"不污染基础依赖"的代价。

## 4. 工具设计

- 名称:`audio_to_subtitle`
- schema(`tools_spec.json` 追加;注意 `tools=` 字节进请求体,影响前缀缓存 —— 一次性变化,可接受):

```
name: audio_to_subtitle
description: 把音频文件转成字幕文件(SRT/VTT/TXT)。给了 text 原稿则"对齐"(文字=原稿逐字、时间来自语音);
             没给则用本地语音识别"转写"。用于用户要求"给这段音频配字幕/转出 srt"等。v1 只支持 wav。
parameters:
  audio_path  (string, required)  待转字幕的 wav 路径
  text        (string, optional)  原稿。给=对齐模式;省略=转写模式
  split       (string, optional)  punctuation(默认,遇任一标点断条)/sentence/none
  keep_punct  (boolean, optional) 字幕是否保留标点,默认 false
  max_chars   (integer, optional) 单条字数上限(超长二次切),默认 18
  gap         (number, optional)  条间空档秒(0=无缝),默认 0
  out_format  (string, optional)  srt(默认)/vtt/txt
  out_path    (string, optional)  输出路径,默认 <WORK_ROOT>/subtitle_out/<音频名>.<ext>
  asr_model   (string, optional)  覆盖档位 tiny/base/small/medium,默认取 SUBTITLE_ASR_MODEL
  lang        (string, optional)  zh(默认)/en/auto
```

- **路径与权限**:`audio_path` 过 `_path_guard("r")`;`out_path` 过 `_path_guard("rw")`(与
  `write_file`/`text_to_speech` 同一道闸)。
- **返回值**:
  `✅ 已生成字幕: <path>(<N> 条 · 覆盖 <X>s · 模式=对齐|转写 · 档位=<model>)`
- **失败归一**:音频不存在/不可读、缺依赖、模型未就绪、非 wav、空音频 —— 都返回可读的**行动指引**,
  不重试、不崩。

## 5. 模块划分

- `wchat_py/subtitle.py` —— **纯逻辑,只用 stdlib**(便于离线闸门):
  - `spoken_count(s)` —— 可发音字符数(中文/英文/数字,不计标点);
  - `split_phrases(text, mode, keep_punct, max_chars)` —— 分句/断条(含超长二次切);
  - `char_times_from_words(words)` —— 词级时间戳 → 字符级时间轴(词内均分);
  - `align_phrases(phrases, char_times)` —— 已知字数比例映射到字符时间轴(字数不齐也能退化对齐);
  - `continuous(times)` / `apply_gap(times, gap)` —— 无缝衔接 / 留空档;
  - `fmt_ts(t, sep)` / `to_srt` / `to_vtt` / `to_txt` —— 序列化(UTF-8,无 BOM);
  - `default_out_path(work_root, audio_path, fmt)` / `fmt_result(...)`;
  - `model_present(model_dir, size)` —— 模型是否已就位(只查目录,不联网);
  - CLI 子命令:`split` / `align` / `serialize`(闸门/调试用)。
- `wchat_py/subtitle_asr.py` —— **唯一接触 `faster_whisper` 的层**,作为子进程入口:
  `python3 -m wchat_py.subtitle_asr <wav> <model> <lang> <model_dir>` → stdout=JSON
  `{"duration":..,"words":[{start,end,word}],"segments":[{start,end,text}]}`。
  - **不依赖 ffmpeg/av**:stdlib `wave` 读 wav → numpy 线性重采样到 16k → **数组直接喂** `transcribe`
    (数组输入跳过 av 解码,绕开 av 19 的 `metadata_errors` 坑)。
- `toolrun.py` —— `audio_to_subtitle` 分支:参数校验 → 探测依赖/模型 → 起子进程 → 回调纯逻辑 → 落盘。
- `installdeps.py` —— `--subtitle [--model X]` 分支:装到 `~/.ct/venv`;`--model` 才下模型。

**子进程 + 懒导入**:主 CLI 从不 import ctranslate2;模型跑完即释放,崩溃/OOM 不牵连会话。

## 6. 执行流程

1. 校验 `audio_path` 非空、存在、后缀 `.wav`、`_path_guard("r")` 放行。
2. 算 `out_path`,过 `_path_guard("rw")`。
3. `find_spec("faster_whisper")`:缺 → 返回 §3 安装指引(**不做任何事**)。
4. `subtitle.model_present(SUBTITLE_MODEL_DIR, size)`:缺 → 返回预下载指引。
5. 起 `_run.py subtitle_asr`(env 传 `SUBTITLE_MODEL_DIR`),拿 words/segments/duration。
6. - **对齐模式**(有 `text`):`split_phrases(text)` → `char_times_from_words(words)` →
     `align_phrases` → `continuous`;
   - **转写模式**(无 `text`):直接用 `segments`(每段 start/end/text);`max_chars` 超长时按标点/均分二次切。
7. `apply_gap`。
8. 序列化 SRT/VTT/TXT,写入,返回摘要。

## 7. 配置(`runtime._apply_runtime_defaults` 里 setdefault;`~/.ct/config` 可覆盖)

| 变量 | 默认 | 说明 |
|---|---|---|
| `SUBTITLE_ASR_MODEL` | `small` | 档位(用户定:small) |
| `SUBTITLE_MODEL_DIR` | `~/.ct/asr/models` | 模型缓存(HF hub 结构) |
| `SUBTITLE_LANG` | `zh` | 语言 |
| `SUBTITLE_TIMEOUT` | `600` | 子进程超时秒 |
| `SUBTITLE_MAX_SECONDS` | `3600` | 音频时长上限 |
| `SUBTITLE_ENABLE` | `on` | `off` 即拒绝字幕调用(明确报"已停用") |

## 8. 测试与闸门(`tests/subtitle_test.py`,全离线,不装重依赖/不下模型)

- 纯函数:分句三模式、`keep_punct`、`max_chars` 二次切、字数守恒、`char_times_from_words`、
  `align_phrases` 1:1 与不齐退化、`continuous`/`apply_gap`、`fmt_ts`、`to_srt`/`to_vtt`/`to_txt` 字节、
  `default_out_path`、`model_present`、`fmt_result`。
- e2e(桩子进程):patch `subprocess.run` 返回固定 JSON → 经 `toolrun._run_tool("audio_to_subtitle", …)`
  真跑,断言写出 SRT 且内容可预期;桩"未装 faster_whisper" → 断言返回安装指引且不崩;
  非 wav → 明确报错;`_path_guard` 拒绝路径。
- 基线同步:`tests/py_tools_test.sh` 两处工具数 `12→11` 改 `13→12`、`12→13` 改 `13→14`(spec 多一条);
  `tests/README.md` 补一行;`run_gates.sh` 追加 `tests/subtitle_test.py`(新闸门追加在末尾)。

## 9. 风险 / 备注

- **不使用 ffmpeg**:`installdeps.py` 明写"ffmpeg 仅测试/兼容用,产品不再依赖";本工具同口径。
- **模型下载时机**:只在 `installdeps.py --model` 时下;工具内不静默下载。
- **字数不齐**:对齐时按比例映射 + 就近取值,退化但不崩;返回注明(如需可加"已近似对齐"字样)。
- **前缀缓存**:加工具会一次性改变 `tools=` 字节(缓存从打折变全价一次),之后稳定。
- **版本漂移**:档位名会随 faster-whisper 上游变;配置解耦,改 `SUBTITLE_ASR_MODEL` 即可。