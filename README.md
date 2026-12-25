# 一键漫画多平台发布器

把一部漫画（图片 + 简介）一次发布到 **B站（专栏文章）**、**百度贴吧（图帖）**、
**e-hentai（图库）**、**再漫画（投稿）**、**小黑盒（图文/文章）** 等多个平台。
提供命令行与图形界面（Web / tkinter）两种用法，基于各平台网页登录态（Cookie）
操作，不做验证码绕过、不采集他人作品。

> 只发布自己拥有版权、或已获得作者授权转载的作品，并遵守各平台内容规范。
> e-hentai 部分内容仅面向成年人；平台接口随时可能调整，遇到失败请查看
> `output/debug/` 下的响应转储再排查。

## 功能

- 一个命令扫描目录里的所有「话」，发布到多个平台
- 图形界面：分字段填 Cookie（或粘贴整段自动拆分）→ 检查登录 → 选择目录或
  “上传漫画”导入（文件夹 / ZIP、CBZ / 图片多选）→ 点“全文预览”核对格式与
  页序 → 一键发布；B站支持扫码登录
- 自动读取 `manga.json`：标题、作者、简介、标签、封面，及各平台专属配置
- 上传前自动压缩/缩放图片（Pillow）：超过大小上限（默认 10MB，可配）的图片
  自动压小，无需处理的图片零拷贝直传；全程只等比缩放，**不会裁剪画面**
- **多平台共享图片预处理**：同一章同时发多个平台时，相同规格的图片只解码/压缩
  一次，结果各平台共享，整批发布结束后统一清理
- B站默认把每话发成**一篇专栏文章**（超上限自动拆篇）；贴吧每楼最多 9 张、首楼
  固定只放封面；小黑盒 ≤30 页发图文、>30 页发文章（文章超 100 页继续拆篇）
- 发布前全文预览：本地真实跑一遍图片处理，展示各平台将提交的标题/正文/字段/
  HTML 结构与逐张图片顺序，自动检查重复页与文件名漏号，全程不联网
- `check` 校验登录态；`--dry-run` 只打印计划不联网；每次发布生成 JSON 报告，
  失败响应自动转存 `output/debug/`
- 支持按平台配代理：国内平台默认直连，e-hentai 默认自动用系统代理
  （海外站连不上时不用手改，开代理软件的系统代理即可），e 站上传前还会查出口 IP
- 内置「配置切换表」：把多套常用的平台账号 + 通用设置存成命名预设，
  网页内随时切换、重命名、删除（存于 `config.profiles.yaml`，更新程序不会动它）。
  **每套预设互相独立**：切换是把这套整套换上去，绝不会把另一套的 Cookie 混进来；
  改完账号点「保存到当前配置」（或「保存配置」）会同时更新预设和 `config.yaml`，
  切走再切回来不会变回旧号
- e-hentai 上传页表单动态解析、字段可配置，站点改版不易写死失效
- 小黑盒：网页创作中心同款签名接口 + COS 直传，可先存草稿核对再发布

## 安装

项目不依赖系统全局 Python 环境即可运行：仓库根目录的启动脚本会准备独立
虚拟环境并自动安装依赖（首次联网下载，之后离线可跑）。

```powershell
# 在项目根目录执行
python -m pip install -r requirements.txt
```

Windows 直接双击 `start.bat`（Web）或 `start-gui.bat`（tkinter GUI）；
macOS / Linux 用 `./start.sh`。

## 本地覆盖更新

旧版本无需重新解压/拷贝整个程序：双击 `update.bat`（或命令行 `python update.py`）
即可把当前目录原地更新到 GitHub 最新版。

- **自动保留**：`config.yaml`、漫画导入缓存（`%TEMP%\mangaupload_imports`）、
  `.venv`、`.tools`、`output/`、`web/assets/fonts/local-*.ttf` 等本机文件；
- 只替换仓库内受版本管理的代码文件。首次更新（旧版还没有记录清单）只覆盖不删除，
  之后再更新会按清单清理已从新版移除的旧文件，不会误删用户自己的文件；
- 更新前自动备份被替换文件与 `config.yaml` 到 `.update_backups/`（旧版备份仍可能含 Cookie，请勿分享整个 output 目录）
  （保留最近 3 份），中途出错自动回滚；
- 更新后自动用新版 `requirements.txt` 同步本机 `.venv`
  （失败不阻断：下次启动 `start.bat` 检测到环境异常会自动重建）；
- 安装依赖时会实时刷新一行进度（例如
  `| [######--------]  45%  1.4/3.1MB  已用 00:12  Downloading Pillow-...whl`），
  不会再出现“卡在初始化”看不出在做什么的情况。
- **下载归档时也有进度条**（`下载中 [####--------] 45% 8.6MB/18.9MB`）；
  网络中断会自动重试 3 次（1.5s / 3s 退避），4xx（地址/分支不对）直接报错不空转。
- **GitHub 连不上会自动换镜像**：直连失败后依次试内置镜像
  （`ghfast.top` / `gh-proxy.com` / `ghproxy.net` / `gh.llkk.cc`），
  都失败才会报错，并给出「开代理 / `--url` 镜像 / 手动下载覆盖」三条做法；
  不想用镜像加 `--no-mirror`。

更新前请先关闭正在运行的程序窗口；需要联网从 GitHub 下载归档（约几 MB）。

```powershell
# 双击 update.bat，或命令行：
python update.py            # 一键覆盖更新
python update.py --check    # 只检查远端是否有新版本

# GitHub 连不上时：新版会自动试内置镜像；也可以手动指定镜像：
python update.py --url https://ghfast.top/https://github.com/hakrelin/manga_uploader/archive/refs/heads/main.zip
```

> 从 git 克隆（目录里有 `.git`）的机器默认走 `git pull --ff-only`，同样不碰
> `config.yaml` 与本机文件；想强制整包覆盖用 `python update.py --force-zip`。

网页/界面标题里的版本号形如 `v0.1.0+68ddf36`，`+` 后面是当前代码的短提交号。
更新完刷新页面，对比一下这个提交号就能确认新版本是否真的生效（旧进程不重启会
继续跑老代码）。

### 老配置能直接用吗（更新后要注意的三处行为变化）

`config.yaml` / `config.profiles.yaml` 更新时不会被覆盖或删除（见上面的保护清单），
老配置里的键也都还认；新增的键（`publish_attempts`、`ip_check` 等）没写就用默认值，
**不需要手改配置**。但下面三处是“行为变了”，更新后会立刻生效：

1. **代理全自动**：以前 `common.use_system_proxy / proxy_url` 会套到所有平台，
   现在没有任何代理设置项——程序自己按「直连 ↔ 系统代理」选路、失败自动切换。
   老配置里留下的 `proxy_url` / `use_system_proxy` 不会报错（前者只当候选项），
   可以随手删掉。
2. **配置预设不再互相“补值”**：切换只写目标预设自己的内容。旧版存下来的预设
   可能已经混进了别套的 Cookie（比如两套贴吧 BDUSS 一模一样），切过去一眼就能看出来，
   各自重新填一次、点「保存到当前配置」即可。
3. **「直接发布」现在会真的发布**：e-hentai 以前把草稿页里的 `Unpublished`
   当成发布成功，小黑盒不传 `draft` 时站点按草稿处理——两者都会显示“成功”但留在草稿箱。
   更新后 e-hentai 会重试到站点真的转成已发布（`publish_attempts`，默认 3 次），
   小黑盒发完会核对草稿箱；真发不出去会明确报失败/部分成功，不再假成功。

## 快速开始

### 速发（1–9 张图 + 链接 + 署名，一键发三个平台）

发几张汉化图 / 转载图，不用建漫画目录：打开 `http://127.0.0.1:8971/single.html`
（工作台右上角「🖼 速发」按钮也能进），拖进 1–9 张图、贴来源链接、填作者/翻译/嵌字，
勾上贴吧 / B站动态 / 小黑盒，点「一键发布」。

- 多张图按**缩略图顺序**发出去：可拖动排序，或用缩略图上的 ← → 调整、✕ 删除；
- 上限 9 张（B站动态单条 9 张是三个平台里最紧的）：贴吧**把 9 张全放在同一楼**
  （不再「首楼 1 张 + 续楼」；整本漫画发布仍沿用首楼封面 + 续楼的老规则），
  B站是 1 条 9 图动态，小黑盒是 1 帖 9 图；

正文按这个格式自动拼（空的行自动省略，预览里可以直接改）：

```
https://x.com/oisiiidoo/status/2128165126734070000
作者：𓆝
翻译：Nonothird
嵌字：hakre
```

- 链接里的分享参数（`?s=19&a=…`）会自动去掉；
- 标题默认「汉化单图」，贴吧 80 字 / B站 60 字 / 小黑盒 30 字自动截断；
- B站强制走**图文动态**（`publish_mode=dynamic`，不发专栏），小黑盒强制走**图文**
  （`image_text`），贴吧按你配好的吧名发主题帖（首楼=正文+图）；
- 图片格式/大小不合适的会自动转 jpg（复用整本发布那套压缩管线）；
- 小黑盒正文按**纯文本块**提交（`type:"text"` + 换行符），换行会正常保留；
  正文里的网址会被小黑盒脱敏成 `x。com/…`（去掉 `https://`、点号换成句号），
  这是站方的外链策略，网页端手动发也一样；
- B站动态的图片上传把 `csrf` 放在 URL 查询串里（只放表单会回 `-111 CSRF 校验失败`）；
- 命令行走同一套逻辑：

```bash
# 单张或多张都行（按命令行顺序发）
python -m manga_uploader single 01.png 02.png 03.png \
  --url "https://x.com/.../status/123" \
  --author "𓆝" --translator "Nonothird" --typesetter "hakre" \
  --platform tieba,bilibili,xiaoheihe --dry-run   # 去掉 --dry-run 才真发
```

### 浏览器前端（推荐）

一键启动（首次运行会在项目目录创建 `.venv` 并从镜像安装依赖）：

```bat
:: 浏览器前端（推荐）：双击 start.bat，或
::   .\start-web.ps1 -Lan    # -Lan = 局域网可访问(0.0.0.0)
:: 桌面 GUI（tkinter 备用）：双击 start-gui.bat，或 .\start-gui.ps1
```

```bash
./start.sh               # Linux / macOS，同样支持 --lan
```

也可以手动启动：

```powershell
# 启动本地服务并自动拉起浏览器（默认只监听本机 127.0.0.1）
python -m manga_uploader --web

# 局域网可访问时显式指定监听地址
python -m manga_uploader --web --host 0.0.0.0 --port 8970
```

浏览器界面覆盖全部功能：平台账号（Cookie 分字段 / 粘贴整段 / B站扫码 /
e-hentai 上传表单配置 / 代理）、漫画与发布（路径输入 / 浏览目录 /
拖入 ZIP·CBZ·图片导入 / 压缩与通用设置 / 章节多选）、发布与日志
（检查登录 / 预览计划 / 全文预览 / 一键发布 / 实时日志）。

「漫画与内容」区顶部有一排**发布平台**按钮，用来快速切换本次要发到哪些平台
（点平台名启用 / 停用，不用回「平台账号」页）：✓ = 已选中且已登录，! = 已选中
但缺 Cookie，+ = 本次不发；改动立刻对「一键发布」「云端定时」生效，想长期保留
再点「保存配置」。

> 命令行方式（`check` / `publish` / `scaffold`）与旧 tkinter 界面
> （`--gui`，双击 `gui.pyw`）保留可用。

### 命令行

```powershell
# 1. 生成一份示例漫画，熟悉目录结构
python -m manga_uploader scaffold examples\my_comic

# 2. 复制配置并填入各平台 Cookie（config.yaml 已被 .gitignore 忽略）
copy config.example.yaml config.yaml
notepad config.yaml

# 3. 检查登录状态（不发布任何东西）
python -m manga_uploader check

# 4. Cookie 过期了？打开浏览器登录，程序自动把 Cookie 写回 config.yaml
python -m manga_uploader login zaimanhua

# 5. 干跑：只看将要发布的计划
python -m manga_uploader publish examples\my_comic --dry-run

# 6. 真发布（发布前会二次确认；加 --yes 跳过）
python -m manga_uploader publish examples\my_comic

# 常用选项
python -m manga_uploader publish examples\my_comic --platform bilibili,tieba   # 只发指定平台
python -m manga_uploader publish examples\my_comic --chapter ch01 --chapter ch02
python -m manga_uploader publish examples\my_comic --parallel                  # 章节并行
```

## 任务中心与故障恢复

- 工作台、定时和速发在确认前汇总图片数量、格式、体积、尺寸及账号检查结果。工作台按编辑后的页面顺序检查，取消提交不会发布或覆盖待替换的原图。定时任务如有未保存的编辑，会先单独确认是否应用到本地。
- 贴吧、B站、小黑盒、再漫画在首次提交主帖前支持按图恢复。图片回执保留一小时，按来源、平台、账号配置和文件内容隔离。重试时复用仍有效的普通图片链接，不保存带授权参数的链接。到期后重新上传。E 站仍使用原有整包或分卷上传。
- 预检使用平台现有登录接口、上传表单或上传信息接口，不会创建测试帖。仍可能在实际提交时遇到验证码、频率限制或审核。

- 工作台和速发会在提交前检查所选账号。遇到账号异常可点「去修改」，保存后自动复查。速发从工作台继承勾选，独立打开时只预选已启用且配置完整的平台。
- 任务中心显示当前输出目录最近 100 次新版发布。相同平台和相同顺序的图片会触发重复提醒，即使标题不同或切换了账号。需要在多个账号发布时请先核对账号再确认。
- 进度按平台和章节写入 output/history。重启后可手动恢复尚未提交或明确失败的项。补发读取原目录和当前账号配置，请先核对文案及目标。处理中断的项标为待核实，先检查平台记录。小黑盒本地主帖已确认时可单独补失败的评论。
- 云端任务只携带选中平台的配置。新版调度服务按失败的章节和平台重试，旧版服务需要同步升级。服务端默认在任务结束约 10 分钟后清理原图和配置，清理后无法直接重试。
- 速发会在本地 output/single 保存原图与文案用于恢复。output 可能包含个人信息，反馈时请使用「任务中心 → 导出脱敏诊断包」，只分享生成的 diagnostics.zip。
- 任务记录不代表平台审核结果。若平台只返回受理提示、要求验证码或连接中断，请先在创作中心确认状态。

## 运行测试

仓库自带 240+ 个不联网的单元/模拟测试，覆盖目录扫描、配置加载、图片预处理与
自动压缩、多平台共享预处理、代理识别、GUI/Web 配置解析、浏览器登录取 Cookie
（WebSocket/CDP 帧解析、Cookie 匹配、等待与取消），以及 B站/贴吧/
e-hentai/再漫画/小黑盒发布器的请求链路（含 B站专栏发布与小黑盒签名）：

```powershell
python -m unittest discover -s tests -v
```

需要真实浏览器的端到端测试默认跳过，想跑加环境变量：

```powershell
$env:MANGA_UPLOADER_LIVE_BROWSER=1; python -m unittest tests.test_browser_login_live -v
```

## 漫画目录约定

```
examples\my_comic\
├─ manga.json          # 元数据（必须）
├─ cover.png           # 封面（可选，仅作记录不参与上传）
├─ ch01\               # 每一话一个子目录
│  ├─ 001.jpg
│  ├─ 002.jpg
│  └─ …
└─ ch02\
   └─ …
```

也可以把**全部是图片**的目录当单本/单话发布；子目录里可放 `chapter.json`
（或 `chapter.yaml`）单独覆盖该话标题/简介。

GUI 的“上传漫画…”支持直接选 **文件夹**、**ZIP/CBZ 压缩包**或**多选图片**：
多话目录原样使用；单本（整目录图片 / 压缩包 / 图片多选）会先弹窗填标题、
作者、简介，再复制到系统临时目录的导入缓存（`%TEMP%\mangaupload_imports`）
并自动生成 `manga.json`。RAR / 7z 请先解压成文件夹再导入。

### manga.json 字段

```json
{
  "title": "我的漫画",
  "author": "作者名",
  "description": "一句话简介，会作为各平台正文/简介",
  "tags": ["原创漫画", "日常"],
  "cover": "cover.png",
  "chapters": [
    { "folder": "ch01", "title": "我的漫画 第01话", "description": "第一话简介" }
  ],
  "platforms": {
    "bilibili": {
      "publish_mode": "article",
      "reprint": 0,
      "topics": ["原创漫画"]
    },
    "tieba": { "forum": "东方吧,漫画吧" },
    "ehentai": {
      "category": "Manga",
      "language": "Chinese (Simplified)",
      "rating": "Safe",
      "extra_tags": ["parody:original"]
    }
  }
}
```

优先级：`chapter.json` > `manga.json` 中 `chapters` 对应条目 > 全局字段；
平台配置里没写的字段用 `config.yaml` 中的默认值。

### 日文 → 罗马音自动转换

“漫画信息”页提供“展会/作者/社团 → 罗马音”和“日文标题 → 罗马音标题”：

- 装了 `pykakasi`（`requirements.txt` 已包含）时自动读取汉字读音并按语义分词，
  如 `例大祭 → Reitaisai`；未安装则回退基础假名表，无法识别的汉字保留原样
  （不丢字）。
- 同人专有读法（例大祭、紅楼夢、博麗、輝針城 等）放在
  `manga_uploader/data/romaji_overrides.json`，GUI 有“编辑罗马音词典”按钮，
  格式 `"原文": "假名读音"`；结果仍可在文本框手动微调。
- 本地引擎质量不足时可接任意 OpenAI 兼容接口（DeepSeek / OpenAI / Kimi 等）：
  GUI 里填 Base URL、API Key、模型并启用，转换失败自动回退本地引擎。

## Cookie 获取

打开对应网站并登录，F12 → Network → 刷新页面 → 点任意请求 → 复制 Request
Headers 里的 `Cookie:`，按下面表格填入 `config.yaml`（GUI 支持分字段填入，
也支持“粘贴整段 Cookie”自动拆分）。

| 平台 | 需要的 Cookie | 备注 |
| --- | --- | --- |
| B站 | `SESSDATA`、`bili_jct`（建议连 `buvid3`、`buvid4`、`DedeUserID` 一起填） | 发专栏/动态需绑定手机；`bili_jct` 是 CSRF 令牌。缺 `DedeUserID`/`buvid*` 时程序会在发布前自动补全（见下方“B站 -352”） |
| 贴吧 | `BDUSS` | 发帖权限受账号/吧等级限制 |
| e-hentai | `ipb_member_id`、`ipb_pass_hash` | 需站方上传资格；通常还需能直连外网 |
| 再漫画 | `token`（建议 `clientId`） | 登录后取 `token`（JWT，**有效期只有 30 天**）；整段 Cookie 粘贴也能自动识别 |
| 小黑盒 | 整段 `Cookie` | 复制请求头 `Cookie` **整段**填入 `cookies.cookie` |

Cookie 会过期（B站 SESSDATA 常见数月），`check` 会提示失效，重新复制即可。
小黑盒比较特殊：粘贴整段 Cookie 时**整段原样保存**（含 HttpOnly 登录态），
不做字段拆分。B站可用“扫码登录”直接获取（需 `pip install qrcode[pil]`）。

### 🌐 浏览器登录（不用再手动复制 Cookie）

不想翻开发者工具的话，每个平台都能让程序自己把 Cookie 取回来：

- **网页版**：「平台账号」→ 对应平台卡片 → **🌐 浏览器登录**
- **命令行**：`python -m manga_uploader login zaimanhua`
  （平台名可换成 `bilibili` / `tieba` / `ehentai` / `zaimanhua` / `xiaoheihe`）

它会用一个**独立档案目录**（默认 `%LOCALAPPDATA%\manga_uploader\browser-profile`，
不影响你平时的浏览器，登录状态会一直留在里面）启动系统里的 Chrome/Edge，打开登录页；
你在那个窗口里正常登录（扫码 / 密码 / 短信都行，验证码不需要程序处理），
程序通过 CDP 轮询浏览器 Cookie，**一登录成功就自动读取并写回 `config.yaml`**。

- 再漫画会额外校验 JWT 的 `exp`：如果浏览器里还是那个**已过期的旧 token**，
  它会继续等你在窗口里重新登录，不会把过期值填回去。
- 网页版在「检查登录」时若发现某平台 Cookie 过期 / 失效 / 缺失，会**自动打开浏览器登录**
  （「平台账号」页顶部有开关可以关掉），不用手动点。
- 档案目录里记住了上次的调试端口，第二次点会复用已经打开的窗口，不用重复登录。
- 找不到浏览器 / 调试端口起不来时，用环境变量 `MANGA_UPLOADER_BROWSER` 指向
  Chrome/Edge 的可执行文件；`MANGA_UPLOADER_BROWSER_HEADLESS=1` 可改成不显示窗口。

## 界面上的发布设置

平台常用设置大多可以在界面直接调节并保存到 `config.yaml`，不需要手改文件：

- **小黑盒卡片 / 工作台“预览与发布”**：「先存草稿」开关、「发布形式」下拉
  （自动 / 强制图文 / 强制文章）、图文分界页数、文章单帖上限、关联社区
  （默认 431327,477625）、关联话题（默认 东方project,东方同人）、站外转载来源。
- **B站**：发布方式（专栏/图文动态）、单篇最多图、原创/转载声明、专栏标签、
  专栏文集（卡片里点“选择/新建文集…”直接从账号现有文集里挑，没有就当场新建）、
  图文动态话题与分类。
- **贴吧**：目标吧名（多个用逗号分隔，发布时依次串行发到每个吧）、每楼最多图、
  图片上传间隔、每吧间隔；卡片上点“检查登录”会显示当前账号昵称。
- **e-hentai**：上传方式（整包 zip / 逐张）、上传后自动发布、附加标签；
  上传表单字段映射点卡片内“上传表单填写…”。
- **再漫画**：单章最多图、传图失败重试次数。

**代理：全自动，不用设置，也没有“填地址”这回事**

每张平台卡片、设置页都不再有代理输入框。程序给每个平台准备一组候选路径，
**按请求自动选、失败自动换**：

| 平台 | 自动尝试顺序 |
| --- | --- |
| 国内站（B站/贴吧/小黑盒/再漫画） | 直连 → 系统代理 → 老配置里残留的代理地址 |
| e-hentai | 系统代理 → 老配置里残留的代理地址 → 直连 |

- 只要代理软件（Clash / v2ray 等）开了「系统代理」，程序自己就能读到，**不用填端口**；
- 直连被掐断（`SSL EOF`、连接重置、超时）会立刻换下一条路径重发同一个请求，
  日志里写 `当前网络路径不可用（…），自动改用系统代理 … 重试`；
- 传大文件前会先探一次（小黑盒连 API 和图片 CDN 各探一次），避免传到一半才失败；
- 老配置里留下的 `platforms.<平台>.settings.proxy_url` / `common.proxy_url` 不会报错，
  只会变成候选之一（`use_system_proxy` 已完全不再影响行为，可以随手删掉）。

e-hentai 上传前还会查一次出口 IP：**发现是香港节点会提示「请使用欧美 IP 上传」**
（香港节点容易被 Cloudflare 拦成 403），失败时这句提示也会跟报错一起给出。
不想检查就在该平台设置里加 `ip_check: false`；卡片上的「检测出口 IP」可以随时看当前节点地区。

### 网络路径自动选择（挂了梯子也不用改设置）

每个平台在启动时拿到一组**候选路径**，按顺序试，哪条通走哪条；传大文件前还会
先用一次轻量请求探一下（`ensure_route`），避免传到一半才发现不通：

| 平台 | 试的顺序 |
| --- | --- |
| 国内站（B站/贴吧/小黑盒/再漫画） | 直连 → 系统代理 → 老配置里残留的代理地址 |
| e-hentai | 系统代理 → 老配置里残留的代理地址 → 直连 |

没有“手填了就锁定”的模式：代理地址只会被当成候选之一，**哪条通走哪条**。
所以“挂着梯子但只开了系统代理/规则模式”时，国内站直连被掐断（SSL EOF、连接重置）
会自动换到代理再试；代理那边按规则把国内域名走 DIRECT 也能通。换路会打一条 WARN
（`当前网络路径不可用…自动改用系统代理 … 重试`），日志里能看清最后走的是哪条。
小黑盒的图片是腾讯云 COS，不走 HttpClient，所以它上传前会单独探测 COS 域名，
并把当前生效的路径（直连或代理）传给 COS SDK。

e-hentai 上传前还会查一次出口 IP：**发现是香港节点会提示「请使用欧美 IP 上传」**
（香港节点容易被 Cloudflare 拦成 403），失败时这句提示也会跟报错一起给出。
不想检查就在该平台设置里加 `ip_check: false`；卡片上的「检测出口 IP」可以随时看当前节点地区。

## 各平台发布逻辑

### 各平台发布内容（标题/正文的“自动 vs 手写”）

工作台①区「各平台发布内容」里的每个字段有两种状态：

- **留空 = 自动**：每次发布都由 composer 按当前漫画信息（标题/作者/社团/简介/标签…）
  实时组合，**不会写进 manga.json**；
- **手写 = 覆盖**：你在界面上改过的字段才会写进 `manga.json → platforms.<平台>.<字段>`，
  发布时以它为准。

所以改完标题/简介后，各平台标题正文会自动跟着变（手写的字段除外）。
如果某个平台栏还是旧内容（早期版本把自动组合结果也写进了 manga.json，等于固化成了覆盖），
点「↻ 按漫画信息重新生成」→ 再点「保存内容」即可清掉；橙色 ⚠ 会列出这些字段。

### B站（专栏文章，默认）

`publish_mode: article`（默认）：

1. `POST /x/article/creative/article/upimage|upcover` 逐张上传正文图片
   （仅 jpg/png、单张 ≤5MB，程序先压缩到 5MB 内；字段/接口版本差异自动回退）；
2. `POST /x/article/creative/draft/addupdate` 先保存草稿取回 `aid`；
3. `POST /x/article/creative/article/submit` 正式发布，输出
   `https://www.bilibili.com/read/cv{aid}`；
4. 单篇最多 `max_article_pages`（默认 100）张，超出按顺序自动拆多篇。

**标签与文集**（同一份 payload，草稿与正式提交都会带上）：

- `tags`：逗号分隔，最多 10 个 / 单个 20 字（超出的自动截断，避免整个提交被拒）。
  取值优先级：manga.json → `platforms.bilibili.tags` → `config.yaml` 的
  `platforms.bilibili.settings.tags` → 漫画顶层的“标签”。
- 文集：`platforms.bilibili.list_id`（数字，直接用）或 `list_name`（名字，
  发布时先查 `GET /x/article/creative/list/all`，命中就复用、没有就
  `POST /x/article/creative/list/add` 新建）。文集接口失败（网络/风控）只记
  一条 warning，专栏照发，只是这次不加入文集。

发帖前会先补全 B站风控依赖的会话 Cookie（`buvid3`/`buvid4`/`b_nut`/`DedeUserID`），
并对所有接口带上浏览器风格的 `Referer`/`Origin`；正式提交（第 3 步）若被风控返回
`-352`/`-412`/`-509`，会按 `submit_retry_wait × 2^(n-1)`（默认 3 次，最多约 15 秒）
退避重试，重试前刷新设备指纹。一直失败时**草稿会保留**，程序会把
`https://member.bilibili.com/platform/upload/text/edit?aid=…` 写进结果与日志，
去创作中心点一次“发布”即可。

旧版图文动态（`publish_mode: dynamic`，参照
[bilibili-API-collect](https://github.com/SocialSisterYi/bilibili-API-collect)）：
上传 `/x/dynamic/feed/draw/upload_bfs` → 发布 `/x/dynamic/feed/create/dyn`，
单条最多 9 张，输出 `https://t.bilibili.com/{id}`。

### 百度贴吧

1. 取 `tbs` 防伪令牌，解析/配置吧 `fid`；“检查登录”会额外读取
   `/i/sys/user_json` 显示当前账号昵称；
2. 逐张上传图片（间隔可配防频控）；
3. 每楼最多 9 张、首楼固定只放封面，正文 + 图片组合发主题帖。

贴吧反爬严格：遇到验证码/风控直接报错停止该帖，不做绕过；新账号建议先养号、
控制发布频率。`forum` 支持填多个吧名（逗号分隔），程序会为每个吧独立发一帖，
按配置顺序**依次串行**执行，并用 `forum_interval`（默认 3 秒）拉开间隔防限流；
某个吧失败不阻断后续吧（全部失败才报失败，部分成功会列出已发布的帖子链接）。

百度偶尔会对完全正常的请求返回 `110003 内部错误` / `210009 系统繁忙`（同一份内容隔几秒
再发就过）：程序对这两个码会 **自动退避重试 2 次**（+6 秒、+15 秒），日志里能看到
「被百度临时拒绝…自动重试」。仍失败说明不是偶发，按提示处理：先用浏览器在目标吧
手动发一帖确认该吧能发（有些吧有等级/吧务限制），浏览器里先过一次验证码，或换个网络再试。
（`230871 发贴太频繁` / `220034 发言太快` 属于真频控，程序不重试，等一会儿再发即可。）

### e-hentai

1. 打开 `https://upload.e-hentai.org/managegallery?act=new` 并动态解析上传表单；
2. 按选项文本匹配分类/语言（`langtag`），汉化默认中文 + `langtype=1`
   （Translated），自动勾选“由专业翻译者翻译”（`langctl`），避免被标机翻；
3. multipart 上传全部页面（zip 整包或逐张，可在界面切换）。**zip 模式直接用原始
   图片打包，不做压缩/缩放**（站点对归档里的单图没有大小限制，压缩只会拖慢并掉画质；
   只有站点不认识的格式如 webp 才会先转成 jpg/png）。逐张模式仍走统一压缩管线；
   **归档超过单次上传上限（`zip_max_mb`，默认 90MB）时自动分卷**：按体积切成多个
   zip，每卷仍是一次普通的整包上传（`files=`），依次追加到同一个画廊，画质不变，
   避免站点前面 Cloudflare 的 `413 Payload Too Large`（关掉 `zip_split_uploads` 就退回单包）；
4. 上传进度**读的是站点自己的进度接口**（上传页里的 `apiuid`/`apikey` + 表单里的
   `PHP_SESSION_UPLOAD_PROGRESS`，POST `/api {"method":"uploadprogress",…}`，约每秒一次），
   把返回的 `progress` 文案转成前端进度事件，传输阶段会显示站点的
   「站点上传进度：Uploading: 42%」，之后是「Processing...」。
   ⚠ 这个进度是**按 PHP 会话**记的：轮询请求必须带上上传页下发的 `PHPSESSID`
   （程序已自动从当前会话复制 Cookie），否则只会拿到兜底的 `Processing...`；
   站点提示单次建议不超过 500MB，超过会自动分卷（见上一条）；
5. 站点先返回“草稿画廊”管理页，程序再调它自己的 Publish Gallery
   （`publish_after_upload: true`，默认）。这一步以前只看响应里有没有
   “published” 字样，而草稿页满屏都是 **Unpublished / Not published yet**，
   于是「还没发布」被当成成功——你选的是直接发布，结果留在草稿箱。
   现在改成：抄页面上的 Publish 按钮地址 → 发请求 → 回读管理页确认
   “This gallery has been published”，没转成已发布就按
   `publish_attempts`（默认 3 次，间隔 `publish_retry_wait` 秒）重试，
   仍不行就报 **失败** 并给出该草稿的 My Uploads 链接，不再假成功。
   `publish_after_upload: false` 才是“只建草稿，由你手动发布”。

上传页常同时有中文/日文等多个标题框，自动匹配容易填错。程序默认只填明确
认识的字段（主标题/简介/标签/分类/语言/评分），并支持 GUI 里按“页面字段名 +
内容来源”逐行自定义映射，结果保存到 `config.yaml` 的
`platforms.ehentai.settings.field_map`。

> **e-hentai 是境外站点：`upload.e-hentai.org` 在国内直连基本连不上（表现为连接超时，
> 日志里是 `ConnectTimeoutError ... connect timeout=30.0`）。** 只要代理软件
> （Clash/v2ray 等）开着「系统代理」，程序就会自动读到并用它，**不需要填任何地址**；
> 系统代理不通时还会自动退回直连再试一次。国内平台（B站/贴吧/再漫画/小黑盒）始终
> 优先直连，不会被这条影响。程序连不上时会把这段提示直接写进报错。
>
> 另外 e-hentai 上传会被 Cloudflare 按地区拦：**香港节点常直接 403**。上传前程序会查出口 IP，
> 是香港就提示「请使用欧美 IP 上传」；卡片上的「检测出口 IP」可以随时确认当前节点地区。

### 小黑盒（图文 / 文章自动选择）

对应网页创作中心（关联社区 / 话题 / 内容声明 / 转载来源与标题正文）：

1. 整段 Cookie 鉴权，请求走网页端同款签名（hkey/_time/nonce）；
2. 图片经平台 COS 直传，正文按网页编辑器结构提交（text 为 JSON 数组，
   图片自动转站内图床）。**图文与文章的图片位置不同**：
   - 图文（link_tag=27）：`[{"type":"text",…},{"type":"img",url,width,height}…]`，
     渲染端自己把 img 块拼成 `<img>`；
   - 文章（link_tag=11）：**图片必须写进第一个 html 块里**
     （`[{"type":"html","text":"<p>正文</p><p><img data-original=…></p>"},…]`），
     因为文章渲染只取 `content[0].text`，后面的 img 块不会进正文。
     只给 img 块会出现“发布成功但文章里没有图”。
3. 默认按页数自动选择发布形式：≤30 页 → 图文，>30 页 → 文章
   （文章单帖上限 100 张，超出继续拆篇；也可在界面强制图文或文章）；
   **超过单帖上限时默认把多出来的图发到首帖评论区**（每条评论最多
   `comment_max_pages` 张，默认 9），不再另发一帖；想恢复旧行为就把
   `platforms.xiaoheihe.settings.overflow_mode` 设成 `post`。
   ⚠ 站点不允许给**草稿**评论（回「该内容已被删除」），但「仅自己可见」的帖子可以。
   草稿超限时默认拆为多份草稿。只有明确选择 `private_comment` 才会将超限草稿
   转为仅自己可见的正式帖并在评论区续图。直接发布仍按原可见性执行。
   评论接口还要求 `_rnd` 签名参数（`"15:" + HMAC-SHA256(盐, 盐+nonce+"{_time}:{nonce}")`），
   已按网页端实现复刻，少了它服务端会回「帖子id错误 / 缺失参数」。
4. 默认关联社区 东方夜雀食堂（431327）+ 东方冰之勇者记（477625），话题
   东方project + 东方同人，内容声明默认 转载 / 已授权 / 站外来源 bilibili。
   编辑器里的 `topic_selection` 只是“常用/推荐社区”列表（**不是全集**，477625
   就不在里面但能正常发），所以程序**只做提示、不改写**你配置的社区 id；
5. `publish_draft` 开启时提交 `draft=1`（只进创作中心草稿箱）；
   **直接发布时不带 `draft` 字段**——2026-11-12 实测：带 `draft=0` 服务端直接回
   「缺失参数」，不传才是正常的公开投稿。发完会做两道核对：
   ① 读草稿箱，内容真被塞进草稿箱就报“仍建成了草稿”并给草稿箱链接；
   ② 用 `link/tree` 回查这篇帖子，查不到或只是「仅自己可见」就报“已创建但对外不可见”
   （多半在审核中），不再只凭接口的 `status=ok` 就宣称发布成功。
6. 图片走腾讯云 COS 直传（`imgheybox-*.cos.<region>.myqcloud.com`）。
   这条连接走了代理节点时常见 `SSLError: UNEXPECTED_EOF_WHILE_READING`，
   结果就是“第 1 帖失败、urls 为空”。所以上传前会先探测这条域名走直连还是走代理，
   **失败会自动在直连 ↔ 系统代理之间切换**（见下面的「网络路径自动选择」），
   COS 上传跟着当前生效的那条路径走；重试 `upload_attempts` 次（默认 3）仍失败才报错，
   报错里会写清上传域名与当前路径。真正的失败现场还会落到
   `output/debug/xiaoheihe-post-*.json`（请求体 + 服务端 status/msg，不含 Cookie）。

### 再漫画（投稿）

对应网页“发布漫画”入口（先看免责声明再点“同意并开始发布”）：

1. `POST v4api.zaimanhua.com/api/v1/comic2/upload/upload/img` 逐张传图
   （multipart 字段 `file`，单张 ≤10MB、单次 ≤500 张）；
2. `POST v4api.zaimanhua.com/api/v1/comic2/upload/submit/chapter` 提交
   `{name, chapter, introduction, downloadUrl, cate, pageUrls}`；
3. 请求头带 `Authorization: Bearer <token>`、`Platform: pc`、可选
   `X-Client-ID`；提交后进入平台人工审核。

作品类型 `cate`：1 原创作品 / 2 原创汉化 / 3 个人扫漫 / 4 转载作品；
同一作品多话使用相同 `name` 即可连载到同一部作品下。

#### ⚠️ token 只有 30 天有效期（“请先登录”多半是它过期了）

`token` 是 JWT，`iat` 与 `exp` 固定相差 30 天。**上传/提交接口会严格校验 `exp`**，
过期后统一返回 `{"errno":99,"errmsg":"请先登录"}`；但账号接口
（`account-api` 的 `userInfo`）不校验 `exp`，过期 token 依然返回 `errno: 0`。
于是现象就是「检查登录没问题 → 一发布就报请先登录」。

程序现在的处理：

1. 发布前本地解出 token 的 `exp`，过期直接报
   “再漫画登录已过期：token（有效期 30 天）已于 X 到期”，**不再白传一遍图**；
2. 剩余不足 3 天时在 `check` 里提醒“建议提前更换”；
3. 万一还是撞上接口的 `errno 99`，直接给出“重新登录复制新 token”的可操作提示
   （并且不再无意义地重试上传）。

修复方式：重新登录 <https://manhua.zaimanhua.com/>，复制 Cookie 里的新 `token`
（整段 Cookie 直接粘进去也行，程序会自动挑出 `token=`），保存后重新发布。
更省事的做法：点「平台账号 → 再漫画」里的「🌐 浏览器登录」，或者命令行
`python -m manga_uploader login zaimanhua` —— 程序会自己开浏览器，登录完自动把新
token 写好（见上文「🌐 浏览器登录」）。

## 多平台图片共享预处理

同一章节同时发布到多个平台时，图片按“允许格式 + 单张上限 + 缩放/质量”规格
统一预处理并做进程级缓存：相同规格的平台共享同一批压缩结果（同一张图只
解码/压缩一次），不再由每个平台各自重复压缩；整批发布结束后统一清理缓存
与临时文件。无需处理的图片保持零拷贝直传。

## 故障排查

- `check` 某平台失败：Cookie 过期/缺失，或账号权限不足。
- 上传返回 412/验证码：平台风控，降低频率、等待或先手动发一帖。
- **选了「直接发布」，e-hentai / 小黑盒却还是草稿**：两个原因都修了，自查时按这两条看：
  1. 开关本身要打开（现在开关旁会直接写当前状态）：
     e-hentai 卡片「上传后自动发布」应为 **直接发布**，小黑盒「发布方式」应为 **直接发布**。
     改完点「保存到当前配置」，否则切一次预设就会被旧快照盖回去。
  2. 程序侧的判断也修了：e-hentai 以前把管理页里的 `Unpublished`（含 `published`
     子串）当成发布成功；小黑盒现在**直接发布时不带 `draft`**（带 `draft=0` 会被服务端
     回「缺失参数」），发完还会对草稿箱 + `link/tree` 各核一次；e-hentai 会重试到真的
     变成已发布（`publish_attempts`）。实在发不出去会明确报失败/部分成功，
     不会再出现“显示成功、结果在草稿箱”。
- **小黑盒报「缺失参数」**（图片/正文都正常，就发帖失败）：2026-11-12 查明是缺
  `_rnd=16:…` 签名参数（网页端 rnd=16 分支：AES-256-GCM 包 `[_time, nonce, pathname]`，
  输出 `16:` + base64url）。程序已补上（只在发帖接口用，评论仍走 `rnd=15` 的 HMAC 版），
  并把 `web_version` 对齐到站点当前值。
- **小黑盒报「验证参数错误」**（多出现在上传/发帖第一步）：签名校验没过，通常是
  Cookie 不完整或与设备号不匹配。到「平台账号 → 小黑盒」点「粘贴整段 Cookie」
  重新贴一次完整头（必须含 `x_xhh_tokenid`），`device_id` 留空，并确认系统时间是自动同步的。
- **点了「一键发布」，某个平台却完全没动静（连报错都没有）**：先看平台卡片的
  开关。填了 Cookie 但「启用此平台」是关的，发布时会被直接跳过——卡片右上角现在会
  写「已填 Cookie，未启用（不会发布）」，发布确认框里也会列出这些平台。
- **小黑盒报「第 1 帖失败 … SSLError: UNEXPECTED_EOF_WHILE_READING」、结果 urls 为空**：
  这是往小黑盒图片 CDN（`imgheybox-*.cos.*.myqcloud.com`）传图时连接被掐断，
  99% 是代理/TUN 把国内流量也劫走了。小黑盒是**国内站，关掉代理保持直连**即可；
  程序会自动重试 `upload_attempts` 次（默认 3），仍失败会给出这条提示。
  真实失败现场会存到 `output/debug/xiaoheihe-post-*.json`（请求体 + 服务端 status/msg）。
- **启动时像卡在「第 3/3 步：安装依赖」**：第一次要下载几十 MB（Pillow/qrcode 等）。
  现在会显示一行实时进度（已下载量 + 百分比 + 已用时间 + pip 最近一条输出），
  只要数字在动就说明没死，耐心等它跑完；若长时间停在 `0B` 不动，多半是镜像连不上，
  程序会自动改用官方源重试，仍失败再检查代理/网络。
- **填的是自己的账号，发出去的却是别人的账号**：网页端「一键发布」/「云端定时」
  用的是**页面上当前的配置**（不是磁盘 `config.yaml`），所以下面几种情况会串号：
  1. 切换了别人给的「配置预设」。**每套预设是完整快照，切换就是整套替换**：
     面板会把「会写入/替换哪些 Cookie」「会清空哪些 Cookie」「会移除哪些平台」先列出来
     再让你确认，切换后还会用当前 Cookie 探测一次实际账号并提示。
     老版本曾让两套预设互相“补值”（A 的 BDUSS 被补进 B），现在不再这么干，
     旧预设里若已经混进了别人的号，切过去看一眼面板的 Cookie 就知道，改完点
     「保存到当前配置」即可纠正；
  2. 「保存配置」与「当前预设」现在会一起更新（响应里带 `profile` 字段，
     提示「已保存配置，并同步到配置预设「X」」）。只写 `config.yaml` 的话，
     切走再切回来会被旧快照盖回去——这也是现在修掉的串号来源；
  3. 同时开着多个标签页/窗口（各自持有一份页面配置），或页面里的 Cookie 与
     `config.yaml` 不一致——发布确认框会显示「使用账号」，不一致时额外标出
     `⚠ 页面里的 Cookie 与 config.yaml 不一致`，日志里也会写 WARN；
  4. 云端定时任务用的是**创建那一刻的快照**：创建后改账号不会影响已排队任务，
     任务列表里的「使用账号」就是它真正会用的账号。
  发帖后想确认，看 `output/report-*.json` 的 `details.account`、或运行日志里的
  「使用账号：tieba=…」一行即可。发现串号先检查这四处，再核对
  `platforms.<平台>.cookies` 是否是你自己的账号。
- **B站专栏一直 `code=-352`（风控校验失败）**：不是程序 bug，是服务端判定这次请求
  可疑。程序侧已尽量消除可改进的因素（补全 `buvid3`/`buvid4`/`b_nut`/`DedeUserID`、
  带 `Referer`/`Origin`、风控错误指数退避重试、失败保留草稿）。仍报错时按顺序处理：
  1. 直接去创作中心（投稿管理 → 专栏草稿）手动发布程序留下的那篇草稿，最省事；
  2. 把 `platforms.bilibili.settings.image_delay` 调到 `1`~`2`（每张图上传后随机
     延时 0~N 秒，N 上限 60，默认 0=不延时），隔几十分钟再发，**不要**把同一篇
     反复提交（重复刷会加重风控）；
  3. 关掉代理/VPN，或换个网络（手机热点）再试；
  4. 确认账号已绑定手机/实名、等级不太低；用该账号在网页端手动发一篇专栏验证权限；
  5. 若响应里带 `v_voucher`，说明B站要求人机验证，先在浏览器登录会员中心完成
     一次验证再回来发布（程序会明确提示，不会盲目重试）。
- **「检查登录」显示的账号昵称是乱码**（如 `闈為潪涔勶紙灏忎竴娈典匠璇濓級` 这种看着
  像中文、其实不是的字）：贴吧接口的 `Content-Type` 声明 `charset=GBK`，正文实际是
  UTF-8，被按 GBK 解就会这样。程序现在按字节强解 UTF-8，并对昵称/错误文案做一次
  “反解自愈”（`闈為潪涔勶紙灏忎竴娈典匠璇濓級` → `非非乄（小一段佳话）`），正常中文
  不会被动。若仍显示乱码：
  1. 看标题里的版本号（`v0.1.0+<提交号>`）确认跑的是最新代码：旧版本、或没重启的
     旧进程会保留老行为，`update.bat` 更新后**重启程序**再点「检查登录」；
  2. 重启后仍是乱码，说明该账号的昵称在贴吧那边本身就是那串字符（多半是早年在
     乱码页面上设置过），此时程序会按原意把它还原显示出来，属于正常表现。
- 发布接口报非预期响应：接口可能更新，把 `output/debug/*.html` 响应保存好
  再调整对应 `publishers/*.py` 的请求参数。
- 图片被跳过：检查格式与单张大小上限（B站专栏仅 jpg/png 且 ≤5MB；图文动态
  与贴吧收 jpg/png/gif；再漫画 ≤10MB）。
- **e-hentai 报 `ConnectTimeoutError` / `Connection to upload.e-hentai.org timed out`**：
  不是账号问题，是本机连不上该站点。确认代理软件（Clash/v2ray 等）开着「系统代理」，
  程序会自动用它；国内站不会被影响。
- **e-hentai 报 403 / Cloudflare 拦截**：多半是节点地区问题——香港节点常见。
  点 e-hentai 卡片的「检测出口 IP」看地区，换欧美节点；上传前程序也会主动提示。
- **国内站报网络错误（SSL EOF / 连接重置 / 超时）**：不用改设置——程序会先直连、
  不通自动换系统代理重试，日志里有 `自动改用系统代理 … 重试` 一行。
  如果两条路都不通，才需要看代理软件是否在跑、节点是否正常。
  老配置里残留的 `proxy_url` / `use_system_proxy` 可以删掉，删了也不会影响行为。

## 项目结构

```
manga_uploader/
├─ cli.py             # 命令行入口
├─ gui.py             # tkinter 图形界面（备用）
├─ web.py / webui.py  # Web 前端服务与共享 UI 逻辑
├─ web/               # Vue3 零构建前端页面
├─ runner.py          # 调度：计划/确认/发布/报告/统一清理
├─ comic.py           # 目录扫描与元数据
├─ composer.py        # 标题/正文组合、罗马音/AI 转换
├─ config.py          # 配置加载与平台默认值
├─ http_client.py     # Cookie/重试/调试转储
├─ browser_login.py   # 🌐 浏览器登录：开浏览器登录并自动取 Cookie（平台规则）
├─ cdp.py             # 手写的 CDP / WebSocket 客户端（只依赖标准库）
├─ util.py            # 图片预处理（共享缓存）/日志/排序
├─ scaffold.py        # 示例目录生成
├─ models.py          # 数据模型
└─ publishers/
   ├─ base.py         # 发布器基类：统一图片预处理与共享缓存
   ├─ bilibili.py
   ├─ tieba.py
   ├─ ehentai.py      # 表单动态解析
   ├─ xiaoheihe.py    # 小黑盒（签名 + COS 直传）
   └─ zaimanhua.py    # 再漫画投稿

gui.pyw               # Windows 双击启动 tkinter GUI
tests/                # 不联网的单元与本地模拟测试
```

新增平台时，实现 `publishers/base.py` 的 `check/plan/publish` 三个方法并在
`runner.py` 的 `PLATFORM_CLASSES` 注册；前端平台卡片在 `webui.py` 的
`PLATFORM_CARDS` 增加即可。
