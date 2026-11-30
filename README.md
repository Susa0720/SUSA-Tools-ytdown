# YouTube解析（YTdown）

YouTube 视频 / 播放列表 / Shorts 下载器，最高 1080p60，多线程分片下载 + 断点续传。搭配 [SUSA Toolbox](https://github.com/Susa0720/SUSA-Toolbox) 食用最佳。

![界面](docs/screenshot.png)

## 能干什么

- **单视频 / 播放列表 / Shorts**：贴链接就解析。带 `list=` 的链接按整份播放列表列出来，并把当前播放的那条高亮。
- **两档画质，只取 avc1**：`1080p60`（format 299）与 `720p60`（format 298）。同高度没有 60fps 版本时取该高度 30fps，帧率列如实显示。最高 1080p60 封顶，4K 视频也只在 1080p60 处封顶。
- **音轨固定原声**：自动挑原声最高码率轨，不做音轨选择（YouTube 的第二条常是自动配音，不用）。
- **多线程分片下载**：默认 4 连接（1–8 可调），每 4 MB 一段独立落盘，断点按已完成分片续传；合并用 `ffmpeg -c copy`，mp4 加 `+faststart`。
- **暂停 / 继续 / 取消**：取消会把临时目录清干净，不留残留。
- **下载封面**：可选，转成 png 与视频放一起。
- **代理开关**：跟随工具箱设置里的代理地址；关掉是真正的直连。

## 环境要求

| 项 | 说明 |
|---|---|
| 系统 | Windows 10 / 11 |
| Python | 3.9 及以上（`-full` 包自带 3.13，无需安装） |
| yt-dlp | `bin\yt-dlp.exe`，或 `PATH` 里的 `yt-dlp` |
| ffmpeg | `bin\ffmpeg.exe`，或 `PATH` 里的 `ffmpeg`（合并音视频、转封面） |
| Node.js | `bin\node.exe`，或 `PATH` 里的 `node`（yt-dlp 解 YouTube 的 JS 挑战需要 JS runtime，缺了会少格式） |

**嫌装环境麻烦，直接下 Release 里的全带包**——yt-dlp / ffmpeg / node / Python 都齐，解压即用。精简包只有程序本体，缺的三件自己丢进 `bin\` 即可，页面上方会提示缺哪项，补齐后点「重试」不用重启。

缺项时的官方下载位置：

- yt-dlp：<https://github.com/yt-dlp/yt-dlp/releases>（`yt-dlp.exe`）
- ffmpeg：<https://www.gyan.dev/ffmpeg/builds/>（essentials，取里面的 `bin\ffmpeg.exe`）
- Node.js：<https://nodejs.org/dist/latest-v24.x/win-x64/node.exe>（只要这一个 exe）

依赖已经内置在 `src/vendor/`（requests、urllib3、certifi、idna、charset_normalizer），**不需要 `pip install` 任何东西**。

## 装进 SUSA Toolbox

方法一：压缩包直接拖进工具箱窗口。

方法二：把 `src/` 目录**整个**复制到工具箱的 `tools/ytdown/`，最终结构是：

```
<Susa Toolbox>/tools/ytdown/
├── tool.json
├── run.bat
├── server.py
├── core/          # deps / net / youtube / downloader / settings
├── static/        # index.html / app.js / style.css
├── assets/        # icon.png / folder.png
├── vendor/        # requests 等依赖
└── bin/           # 可选：python / yt-dlp.exe / ffmpeg.exe / node.exe
```

`run.bat` 会优先用 `bin\python\python.exe`，没有才退回系统 `python`。

## 直接跑（不装工具箱）

```
cd src
run.bat
```

启动后 stdout 只打印一行 `PORT=<端口>`，浏览器打开 `http://127.0.0.1:<端口>/` 即可。

## 结构与实现要点

| 文件 | 干什么 |
|---|---|
| `server.py` | 单文件 HTTP 服务：静态资源、`/api/parse`、`/api/quality`、`/api/dl/*`、目录选择、代理开关 |
| `core/youtube.py` | 调 `yt-dlp -J` 解析，归一化成统一模型；只收 https 直链，排除 m3u8 与 storyboard |
| `core/downloader.py` | 分片并发下载 / 续传 / 合并 / 暂停取消 |
| `core/deps.py` | 三件套探测：`bin\` → `PATH` → 报缺项 |
| `core/net.py` | 代理读取（工具箱 `data\shell.json` → `SUSA_PROXY`）与会话 |

几个踩过的坑，写在这里省得再踩：

- **必须有 JS runtime**：yt-dlp 解 YouTube 需要 node（`--js-runtimes`），缺了会静默少格式。standalone `yt-dlp.exe` 自带 ejs 求解脚本，不用再传 `--remote-components`。
- **单连接被限速**：YouTube 单 TCP 连接只有 0.2–3 MB/s，4 连接并发能到 12 MB/s，所以下载必须分片多连接。
- **播放列表预取会触发风控**：`-J` 每条视频一次，请求太密会被判机器人（`Sign in to confirm you're not a bot`），之后 45–60 s 内全不通。现在固定 3 并发 + 每条错开 1.5–3 s，28 条约 84 s，100 条约 5 分钟。

## 已知限制

- 不做登录、不导 cookie。公开视频的最高画质本来也不需要登录。
- 播放列表逐条补画质是后台慢慢跑的，条数多的时候要等；失败条目暂时没有单独重试入口，重新解析整份即可。
- 只处理 YouTube，不认其它站点。

## 许可

MIT，见 [LICENSE](LICENSE)。
