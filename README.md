# 抖音直播工作台

macOS 本机运行。监测和录制由 DouyinLiveRecorder 执行，剪辑使用本地 ffmpeg-skill 和 SenseVoice 或 whisper.cpp，投稿通过 social-auto-upload 的 DouYinVideo 组件和独立 Chrome 完成。模型与第三方工具均在仓库外。没有云端任务、远程控制端口或定时发布。

## 启动

在项目目录执行以下命令，也可以双击「启动监控.command」。

```bash
python3 main.py
```

保留终端。锁屏可继续运行，机器进入睡眠、关机或断网会影响监测。按 Control+C 结束。先确认没有在录制。监控期间不要启动旧录制器。新入口有独占锁，另会检查从录制器目录启动的旧 Python 进程。

终端延用原监控界面。录制中按主播统计，等待转码、剪辑中、待审核及失败按场次统计。查看输出位置和复核原因用 `./studio jobs`。修好配置后用 `./studio retry 任务ID` 重排失败任务。剪辑日志在 `~/Library/Application Support/DouyinLiveStudio/editor.log`。

## 安装和本地配置

这台 Mac 复用同级目录的现有安装。新机器需要 Chrome、Python 3.12 或 3.13、uv、Git、ffmpeg、Node.js、whisper-cli 和已安装的 ffmpeg-skill。建议运行下方脚本安装中文模型。示例路径按实际调整，可以在本机 shell 配置中导出，切勿提交配置。

```bash
# 可选的 Whisper 备用模型放在 ~/Library/Application Support/DouyinLiveStudio/ggml-base.bin
./install_sense.sh
export FFMPEG_SKILL="$HOME/.agents/skills/ffmpeg-skill/scripts"
./setup.sh
python3 -m unittest -v
./studio browser-test
```

可选变量 RECORDER 和 SAU 指定现有项目根目录。默认查找 ../outputs/DouyinLiveRecorder 和 ../social-auto-upload，否则 setup.sh 将两个指定版本装入本机应用支持目录下的 vendor。依赖路径自定义时从同一终端运行。首次安装后在录制器的 config/URL_config.ini 每行填一个直播间地址，例 `https://live.douyin.com/直播间号`，用实际数字替换直播间号。已有主播和 config/config.ini 沿用。新安装默认原画、每 1800 秒分段、TS 转 MP4、保存到 ~/Downloads。已有配置可在录制器本地修改。集成运行时禁用转码后删除原文件，注意 TS 和 MP4 会同时占用磁盘。

## 中文语音识别

运行 `./install_sense.sh` 下载并校验 SenseVoice int8 和词表，在本机工作台的 sense 目录建立独立环境。已有模型可指定目录 `./install_sense.sh /path/to/models`，需包含 model.int8.onnx 和 tokens.txt。原声和转写均在本机处理。未安装时使用本机 Whisper。显式指定 STUDIO_MODEL 会强制使用该 Whisper 模型，切回 SenseVoice 请取消该变量再启动。

同一段音频分成 6、8 和 10 秒的窗口分别转写，按文字匹配程度筛选字幕。匹配分只表示两遍结果的一致程度，多轮识别也可能听错。多人抢话、口音和背景音乐仍需人工复核。模型与缓存不进仓库。

## 下播与剪辑

- 录制器在内存中接入事件，源码不变。仅处理抖音明确直播状态 2 和结束状态 4。轮询失败、录制进程退出和切段没有结束事件。首次成功的结束轮询立即写入本场队列。网络或录制器本身的轮询间隔会影响发现时间。
- 任务保存在本机工作台目录。独立低优先级进程检查本场文件，等待 MP4 出现、连续 15 秒大小和时间稳定且没有进程写入。异常退出后按场次与分段进度恢复，正在处理的分段会重新执行。单个 TS 转换失败会暂停本场，排查后再 retry。
- 每个录制分段最多留一条 30～90 秒的候选。优先紧凑的提问、转折和真实反应，结合对白、音量变化和笑声线索。只有响声或重复文本时跳过。
- 单音轨 AAC MP4 的音频和视频时长不一致时，读取采样时间表核对缺失时间，将字幕映射回原片。仅在连续区间内剪辑，绝不填造缺失的声音。JSON 的 windows 依次记录原声起点、终点和应加的秒数。无法核对、跨断点或没有足够连续对白时留待复核。
- 输出在 ~/Downloads/抖音直播/主播名/切片/。MP4 竖屏 1080×1920、30 fps，原声响度归一化，画幅不裁切。标题优先选对白，旁边有 ASS、六帧 PNG 和 JSON。未启用自动发布时，自动结果留待复核，尤其留意人名、口音、多人对话和自动标题。文件重名会保护原文件。切片元数据仅在本地。
- 复核后可改 ASS，使用 JSON 中的原片起止秒数重新导出到新文件。修订时同步修改 ASS 里的标题。文件内字幕已烧录，检查器可能提示缺少独立字幕轨。

```bash
./studio edit "/路径/原片.mp4" "/路径/切片/自定标题.mp4" --span 120 165
./studio edit "/路径/原片.mp4" "/路径/切片/校对标题.mp4" --span 120 165 --ass "/路径/已校对.ass"
```

## 自动发布

默认关闭。先执行 `./studio auto bind`，再双击「登录发布.command」并扫码。绑定首个可唯一识别的创作者首页抖音号。绑定后每 5 秒检查一次本地队列，仅处理开启绑定后下播的场次。每个分段剪出成片后直接提交，标题用文件名，简介留空。识别不确定的字幕可能缺失，已跳过的素材、旧任务和手动导出文件不会自动投稿。原片和切片均保留。

- `./studio auto status` 显示 binding（等待绑定）、on（已启用）、paused（暂停）或 off（关闭）。`./studio status` 检查发布窗口是否在线。
- 保持专用窗口开启。关闭时新任务保留，重新双击「登录发布.command」后继续处理。锁屏可用，睡眠时暂停。
- 账号不匹配、需要验证、文件发生变化或投稿结果不明时，查看专用窗口并核对作品管理页，处理后执行 `./studio auto resume`。已锁定的投稿不会重复提交。
- `./studio auto off` 停止后续自动投稿，已提交的作品不会撤回。重新绑定会从新的绑定时间开始。
- `./studio jobs` 显示剪辑任务状态，review 表示剪辑结束。自动投稿结果另记在本机工作台 auto-results 目录，按任务和成片名查找。

## 手动发布

1. 双击「登录发布.command」或另开终端执行 `./studio browser`。只在这一步启动独立 Chrome。首次在官方网页扫码，后续复用本机 chrome 目录。不要关闭专用页或用它浏览其他内容。未启动时上传会直接停止。
2. `./studio status` 只看连接。`./studio check` 会导航到投稿页检查登录，编辑草稿时不要执行。每次投稿先核对创作者首页显示的抖音号和作品列表；页面未显示抖音号或账号不符时停止。遇到本人验证在原页面操作，勿发送验证码。发布终端可见提示。
3. 人工检查选中的成片后运行以下命令。将示例抖音号、文件、标题和文案改为真实值。默认只填投稿页并留给本人点发布，确认要由程序点击时在本次命令末尾添加 `--submit`。不要对已经打开的草稿再运行一次。程序不替你选择自主声明，按平台提示如实操作。

```bash
./studio publish "/路径/切片/标题.mp4" --account "目标抖音号" --title "标题" --desc "发布文案"
```

4. 使用 --submit 后程序会等待作品管理页按标题核对，并记录审核中、已列出、未通过或待核对。管理页仅核对首屏加载到的作品，审核中不代表公开。手动点击发布请在管理页自行确认。同文件内容的自动提交使用本机指纹记录防重，未确认结果禁止自动重发。切勿自动清空 posts 目录。退出用 `./studio close`。
5. 只有本机用户可以访问控制套接字；账号登录资料、投稿记录和队列位于 ~/Library/Application Support/DouyinLiveStudio。删除 chrome 目录会丢失专用登录。平台仍可要求重新验证。

## 验证边界

`python3 -m unittest -v` 用临时目录、模拟房间状态和替身浏览器验证录制状态转移、分段、重连、转码等待、重启恢复、内容防重和账号不符。 `./studio browser-test` 使用临时 Chrome 档案和本地页面验证窗口复用与重启保留数据。两种测试均不发布视频。平台改版后选择器可能需要更新。
