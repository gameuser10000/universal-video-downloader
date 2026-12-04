# 通用视频下载器（粘贴网址 → 自动匹配脚本）

把原来分散在 `91md/`、`cableav/`、`porntrex/`、`missav/` 的脚本，收拢成一套「输入网址就自动识别并调用对应脚本」的软件。

> **不想装 Python？** 到本仓库 **Releases** 页下载打包好的 EXE，解压即用。
> 仓库本身只含源码，不含二进制与浏览器（见下方「从源码运行」）。

## 从源码运行

```bash
pip install -r requirements.txt
playwright install chromium      # 浏览器绕过需要
python gui.py                    # 图形界面（pywebview）
python cli.py "<网址>" --probe   # 命令行探测
```

依赖：`requests`、`beautifulsoup4`、`lxml`、`pywebview`、`playwright`、`pyperclip`。
默认下载目录为用户主目录下的 `videos`，可用环境变量 `VIDEOS_ROOT` 覆盖。

## EXE 版（无需 Python，见 Releases）

Release 压缩包内含：

- `通用视频下载器.exe` —— 双击打开图形界面（无黑色控制台窗口）
- `通用视频下载器_CLI.exe` —— 命令行版，用法：`通用视频下载器_CLI.exe <网址> --probe`
- `sites.json` —— 站点规则，可直接用记事本编辑扩展
- `ffmpeg.exe` / `ffprobe.exe` —— 随程序附带，用于把 TS 无损转成真 MP4
- `ms-playwright/` —— 随程序附带的 Chromium，供 Cloudflare / 反爬页面浏览器绕过使用（无需另装）

重新打包 GUI：`python -m PyInstaller --noconfirm --clean UniversalDownloader.spec`
（务必保留 spec 里的 `cf_bypass / playwright` hiddenimports，详见下方注意事项）。

## 用法

### 图形界面（源码方式，需 Python）
双击 `启动_通用下载器.bat`：

界面分六区：
1. **网址输入**：支持一次粘贴多个网址（每行一个），批量依次处理；「粘贴剪贴板」一键导入
2. **匹配结果**：实时显示识别到的站点、适配器、网址类型
3. **下载选项**：列表页数、分片并发、码率、保存目录
4. **操作栏**：识别站点 / 探测 / 开始下载 / 停止 / 打开目录 / 站点规则库 / 历史记录 + 进度条
5. **结果表格**：每个视频一行，显示标题、站点、状态（完成/失败/跳过）、保存位置；双击行打开所在目录
6. **运行日志**：详细过程输出

推荐流程：先点「探测」确认解析到的条目 → 检查无误后点「开始下载」。下载历史自动保存到 `history.json`。

### 命令行
```bat
set PY=C:\Users\25034\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe

:: 探测
"%PY%" cli.py "https://missav.ws/xxxx" --probe

:: 下载演员页前 3 页
"%PY%" cli.py "https://www.porntrex.com/models/xxx/" --pages 3 --workers 16

:: m3u8 直链
"%PY%" cli.py "https://cdn.example.com/v/123/index.m3u8" --quality high
```

## 界面风格（Claude 温暖极简）

- 暖色调主题：浅色为暖米白 `#FAF9F5` 背景 + 纯白卡片 + `#E5E4DF` 细边框；暗黑为暖深炭 `#21201E` + `#2A2926` 卡片。无渐变、无厚重阴影。
- 赤陶橙 `#D97757` 仅用于「开始下载」主按钮与当前激活导航标签；「停止」用柔和砖红文字/细边框，其余辅助按钮白底细边框。
- 软件名与卡片标题用衬线体（Georgia / Noto Serif SC），导航与表格用无衬线体，链接/路径/分片数字/日志用等宽字体。
- 卡片圆角 12px、控件圆角 8px；表格仅保留极细横向分隔线，悬停行浅色反馈。
- 浅色 / 深色 / 跟随系统三套主题；界面为纯 HTML/CSS/JS，与业务逻辑分离。
- 画质三档：`Low / Mid / High`（low/mid/high），下载页与索引页均可切换；选流按目标档位优先，
  不可用时向低、向高回落；CLI 用 `--quality low|mid|high`。

## 演员索引库：重建 vs 更新

- **重新建索引**（粘贴网址 → 发帖索引全部建库 / 批量建库）：采用 **rebuild 模式**，
  用本次抓到的完整列表**覆盖**同名旧索引，并按 `page_url` 继承已下载状态
  （status / local_path / 日期 / 媒体地址）。旧库若是半截的（如中途 403 只抓了 80 页），
  重建后会变成完整列表，不用手动删除旧库；已下载过的视频不会重复下载。
- **更新 / 全部更新**（左侧列表的「更新」按钮）：采用**增量模式**，只往旧库补新条目，
  速度快，适合日常追新。

## 直链预热（后台）

- 索引建完后可**在后台预热直链**：并发解析每条 pending 视频的详情页，把 m3u8/mp4 直链
  缓存回索引（`media_url` / `media_quality`），之后「一键下载全部」直接下载，**不再逐条解析**。
- 默认**建库后自动预热**（Low 质量），可在索引页顶部取消勾选「建库后预热」；也可随时手动点
  「⚡ 预热直链」按当前质量预热。预热在后台跑，不占下载通道，可边预热边下载。
- 预热只写 media 字段，不碰下载状态（status / local_path）；已缓存且质量一致、已完成的条目自动跳过。
- 预热解析同样走 Cloudflare 浏览器绕过通道（后台 Worker），遇到 403 会自愈重试。
- **开始下载时会自动暂停后台预热**（两者共用浏览器 Worker，避免下载排队卡住）。

## 年份与日期的提取

- 日期只从**有明确语义的标记**提取（发行日期 / `og:video:release_date` / `datePublished` / `uploadDate`），
  不再用裸 `YYYY-MM-DD` 全页匹配——否则页面上的截图文件名（如 `Screenshot 2026-06-08.png`）
  会被误当成发布日期，把 2021 的视频标成 2026。
- KVS（porntrex）详情页没有精确日期，只有主视频信息区的相对时间（如 `5 years ago`），
  用它换算年份；相关视频区的相对时间不会被误取。
- 一旦拿到真实完整日期，`year` 以 `date[:4]` 为准；只有相对时间时只更新 `year`，`date` 留空。
- 每次「补全年份 / 全部补年份」会先自动校正存量数据中有真实日期但年份不符的条目。
- 年份插值仅用于既无真实日期也无相对时间的条目。

## MissAV 解析修复

- MissAV 详情页的 m3u8 藏在 packed JS 里，解包用一次性 token 替换（避免旧版迭代替换互相污染，
  导致大量视频报"未提取到 m3u8"）；解包后清理 URL 尾部反斜杠再入库。
- 站点把磁力/种子链接（`magnet:?xt=urn:btih`、keepshare）伪装成 mp4 直链的，自动识别并跳过，
  不再重试 4 次后报"返回 HTML 非视频"。这类资源本工具不支持（仅 m3u8/mp4 直链）。
- MissAV 详情页解析**直接优先走浏览器通道**（带 3 次重试），不再先发必然被 CF 拦截的普通 HTTP
  请求，从源头消除"解析异常: HTTP 403"。

## 无内置规则也能识别（自动指纹）

- 内置规则与 `sites.json` 都未命中时，软件会访问目标页面，按 HTML 特征自动判断站点程序类型：
  - `player_aaaa` / 苹果CMS API → maccms
  - `video_N_url` / KVS 分页 → kvs
  - `wp-content` + `/info-N.html` → wordpress
  - packed JS + surrit CDN → missav
- 识别成功后动态生成适配器规则（referer/origin 用当前域名），按对应程序解析；识别不出来则回退 generic。
- 「识别站点」按钮与下载/建库都会走这套智能识别；日志显示 `[自动识别] 域名 -> 适配器 (置信度)`。

## 自动换盘（空间不足）

- 下载前检查目标盘剩余空间，低于阈值（默认 2GB）时自动切换到其他有空间的盘，
  保持完整目录结构（如 `C:\Users\me\videos\missav\a.mp4` → `D:\Users\me\videos\missav\a.mp4`）。
- 候选盘优先级：环境变量 `VIDEO_DISKS="D:\\,E:\\"` 指定的目录；未设置则自动枚举本机所有固定盘。
- 阈值可用 `CF_DISK_MIN_FREE` 设置（字节）。所有盘都不足时保持原路径并提示。
- **下载中途也会换盘**：m3u8 每批分片完成后按剩余量预估空间，不足则把已下载分片迁移到新盘继续；
  mp4 直链每 100MB 检查一次，不足则迁移 `.part` 续写。换盘后通过回调更新索引里的本地路径，
  不会下到一半因空间不足中断，也不会记错文件位置。

## 工作流程

```
粘贴网址
   ↓ normalize_url（补 https、去引号）
registry.match_site()  ← 内置规则 + sites.json 自定义规则（域名正则）
   ↓ 返回 site / adapter / referer / origin / CDN 列表
registry.classify()    ← direct / detail / list / actress / model / search
   ↓
extractors.ADAPTERS[adapter]()  ← 把网址解析成统一条目 {title, media_url, ...}
   ↓
engine.download_m3u8() / download_direct()  ← 并发分片 / 断点续传 / CDN 轮换 / ffmpeg remux
   ↓
E:\videos\<站点>\<标题>.mp4
```

## 文件结构

| 文件 | 作用 |
|---|---|
| `build_exe.ps1` | 打包脚本，生成 `release\` 下的两个 exe |
| `gui.py` | tkinter 增强图形界面：批量网址、结果表格、进度条、历史、规则管理 |
| `cli.py` | 命令行入口 |
| `core.py` | 调度层：匹配→解析→下载，CLI 与 GUI 共用 |
| `registry.py` | 站点规则表 + URL 路由器（域名正则匹配、类型判定） |
| `extractors.py` | 站点适配器：maccms / wordpress / kvs / missav / generic |
| `engine.py` | 下载引擎：m3u8 并发分片、CDN 轮换、低码率选流、ffmpeg remux、mp4 断点续传；`Client` 在 403/challenge 时自动切浏览器兜底 |
| `cf_bypass.py` | 浏览器绕过：Playwright + 指纹伪装 + CF/Turnstile challenge 等待 + Cookie 回传；三模式 auto/force/off |
| `sites.json` | 自定义站点规则（追加即可，无需改代码） |
| `tests/` | 冒烟测试 + 端到端测试（本地 fixture，不依赖外网） |

## Cloudflare / 反爬绕过

受 Cloudflare / Turnstile / 反爬验证保护的站点（如 missav），普通 HTTP 请求常返回
403 或 challenge 页面。软件内置浏览器自动化兜底：

- **流程**：普通请求 → 命中 403/429/503 或 challenge 页 → 自动用带指纹伪装的
  Chromium 打开同一网址 → 等待验证通过 → 把页面 HTML 与 Cookie（含 `cf_clearance`）
  回传给下载会话 → 后续分片/直链继续走高性能 requests。
- **三种模式**：
  - `自动`（默认）：只在被拦截时启用浏览器，日常站点零额外开销。
  - `强制`：所有网页解析都走浏览器，适合 CF 规则严格、普通请求直接 403 的站点。
  - `关闭`：完全不启动浏览器。
- **图形界面**：下载选项区「绕过」处的 自动 / 强制 / 关闭 三态按钮。
- **命令行**：`--browser auto|force|off`，例如
  `通用视频下载器_CLI.exe "https://missav.ws/xxxx" --probe --browser force`
- **环境变量**：`CF_BYPASS_MODE=force`、`CF_HEADLESS=0`（用有头浏览器）、
  `CF_PROXY=http://host:port`、`CF_WAIT_MS=45000`、`CF_COOKIE_FILE=路径`。
- **Cookie 复用**：验证通过后保存到 `cf_cookies.json`，下次运行自动带上，减少重复验证。
- **浏览器**：release 目录随附 `ms-playwright/`，整包拷走即可用；源码运行时若缺浏览器，
  执行一次 `playwright install chromium`。
- **重新打包务必保留绕过模块**：GUI 用 `UniversalDownloader.spec` 打包，
  该 spec 的 `hiddenimports` 必须包含 `cf_bypass / playwright / playwright.sync_api`
  且执行了 `collect_all('playwright')`；漏掉会导致 exe 里 `import cf_bypass` 静默失败、
  missav 等 CF 站点全部退化成 HTTP 403。engine.py 已改为顶层 import cf_bypass 以便静态分析发现，
  但 spec 的 hiddenimports 仍需保留（PYZ 里的模块名已验证）。
- **浏览器 Worker 复用**：`cf_bypass` 用一个常驻后台线程持有 Playwright + 复用浏览器实例，
  所有绕过请求串行排队、每次只 new_context。这样并发补年份/建索引时不会因反复新建 Chromium
  触发 CF 风控（旧版每个请求新建浏览器，高并发下大量 403）。带 Cookie 失败会自动无 Cookie 重试，
  避免污染 Cookie 导致误判挑战。
- **禁止双开**：GUI 启动时有命名互斥体，重复打开会提示并退出。双开会让两个进程同时读写同一
  索引文件，`os.replace` 竞争导致 `WinError 5 拒绝访问`。索引保存已用唯一临时名 + 重试加固。
- **年份补全报错排查**：若仍见 `[并发插值标年份] #N 探测失败: HTTP 403`，
  先确认没有第二个下载器进程在运行，删除 `cf_cookies.json` 后再试（污染 Cookie 会自愈）。
- **关闭即真正退出**：GUI 注册了窗口 closing 事件，关窗时取消后台任务、关闭浏览器 Worker，
  并强制结束进程，避免 pywebview(edgechromium) 关窗后 Python 进程/后台线程残留成僵尸进程。
- **单实例**：用程序目录的 `.downloader.lock`（记录 PID + 存活探测）保证只开一个窗口，
  双开会提示并退出，杜绝两个进程同时读写索引文件。
- **停止即时生效**：点「停止」会设置 `cf_bypass.abort()`，让正在等待的 challenge 循环立刻返回、
  队列里未处理的浏览器任务直接丢弃，不再等 35 秒超时；新一轮任务开始时自动清除停止信号。

## 内置站点

| 站点 | 适配器 | 说明 |
|---|---|---|
| missav.ws/.com/... | missav | 解 packed JS 取 m3u8，surrit CDN 轮换；CF 拦截需先过浏览器验证 |
| 91md.me/... | maccms | 苹果CMS，API 搜索优先，player_aaaa 解析 |
| cableav.video | wordpress | Vidorev，抓 `/info-N.html` 详情页的 mp4 |
| porntrex.com | kvs | KVS，模型页翻页抓 `/video/` 详情页 mp4 |
| 其它任意站点 | generic | 从页面提取 player_aaaa / video_url / `<video src>` / 裸 m3u8·mp4 链接；列表页抓同域详情页逐个解析 |

## 新增站点（不写代码）

编辑 `sites.json`，往 `sites` 数组里加一项：

```json
{
  "site": "新站名",
  "domain": "(?:^|\\.)newsite\\.com$",
  "adapter": "generic",
  "referer": "https://newsite.com/",
  "origin": "",
  "cdns": [],
  "note": "说明文字",
  "patterns": {"detail": "/video/", "list": "/list/"}
}
```

`adapter` 可选：`generic`（通用提取，多数站够用）、`maccms`、`wordpress`、`kvs`、`missav`。
`patterns` 用于判定网址类型，不填则用通用启发式规则。

## 与原脚本的关系

- 原目录（`91md/`、`cableav/`、`porntrex/`、`missav/`、`通用工具/`）保留不动，可继续单独使用
- 本软件复用了原脚本里已验证的解析思路（player_aaaa、packed JS、surrit CDN、ffmpeg 容错 remux），但把重复的下载代码合并成一套参数化引擎
- missav 的本地年份索引下载（`download_from_index.py`，零 CF 零搜索）仍走原脚本，因为它依赖已建好的 `year_index/`

## 测试

```bat
"%PY%" tests\_smoke_test.py
"%PY%" tests\_gui_test.py
"%PY%" tests\_e2e_test.py
```

端到端测试会起本地 HTTP fixture 服务器，覆盖：详情页 mp4 直链下载、m3u8 分片下载+remux、探测模式（只解析不下载）。
