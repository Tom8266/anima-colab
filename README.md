# Anima Colab → Android

[![CI](https://github.com/Tom8266/anima-colab/actions/workflows/ci.yml/badge.svg)](https://github.com/Tom8266/anima-colab/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

手机 App（Kotlin + Jetpack Compose）通过 **Cloudflare 快速隧道 + token 鉴权** 连接 Google Colab，
支持 **Anima 与 MOSS-Image-SFT 文生图**，以及 **Qwen3.8-27B 独立多轮聊天**。生图支持 T4 / TPU v5e1；
MOSS 与聊天首版使用免费 T4。生图和聊天在同一 Colab 会话内互斥切换，复用 PAIR 与模型缓存。
不搬 ComfyUI 前端，只保留手机真正需要的功能。

界面按 Google 最新设计语言 **Material 3 Expressive** 重做：深/浅色 + Material You 动态取色、
弹性物理动效、表现力排版与形状库、Expressive 组件（短导航栏、波浪进度、SplitButton、浮动工具栏）。

```
┌──────────────┐   HTTPS / WSS   ┌──────────────────┐   HTTP/WS   ┌───────────────┐
│ Android App  │ ──────────────> │ Cloudflare 快速隧道 │ ──────────> │ Colab VM       │
│ Kotlin+Compose│   Bearer token  │ (trycloudflare)   │             │ gateway:8081   │
└──────────────┘                 └──────────────────┘             │   ↓ token 校验  │
                                                                  │ ComfyUI:8188   │
                                                                  │ llama.cpp:8000 │
                                                                  │ (仅 127.0.0.1) │
                                                                  └───────────────┘
```

## 下载 / 安装

- **[最新 Release](https://github.com/Tom8266/anima-colab/releases/latest)**：提供 debug 签名的测试 APK，安装后即可连接 Colab。
- 也可以本地构建：`scripts/build.sh` → `scripts/install.sh`（需要 JDK + Android SDK + adb）。

## 目录

| 路径 | 内容 |
|---|---|
| `android/` | App 源码（Gradle 9.9 / AGP 9.5.1 / Kotlin 2.4.21 / Compose BOM 2026.09 / material3 1.5.0-rc01） |
| `colab/anima_colab.ipynb` | 备用服务端笔记本（ComfyUI 生图或 llama.cpp 聊天 + 网关 + 隧道） |
| `colab/gateway.py` | token 鉴权反向代理（App 只需要它暴露的接口） |
| `colab/build_notebook.py` | 由模板生成 ipynb（改服务端代码后重新生成） |
| `docs/contract.md` | App ⇄ 网关 ⇄ ComfyUI / llama.cpp 接口契约（开发对齐唯一依据） |
| `docs/DESIGN.md` | 重设计规范：M3 Expressive 令牌、共享组件 API、屏幕蓝图、验收清单 |
| `docs/design/m3-expressive-reference.md` | Google 最新设计标准研究：色彩/字体/形状/动效/组件 API/QA 清单 |
| `docs/device-debug.md` | 不亮屏调试 Android（scrcpy 熄屏镜像 / 无线调试 / 护 AMOLED） |
| `docs/screenshots/redesign/` | 重设计后的真机截图（深/浅色、动态取色、各页面状态） |
| `docs/colab-setup.md` | Colab 端使用与排错 |
| `scripts/build.sh` / `install.sh` | 构建 debug APK / adb 安装启动 |
| `scripts/dev.sh` / `scrcpy-off.sh` | 真机熄屏调试入口 / 独立 scrcpy 窗口 |
| `scripts/mock_gateway.py` / `device_shots.sh` | 本地 mock 网关 + 真机自动截图（视觉 QA 用，无需 Colab） |
| `scripts/extract_notebook.py` | 把 ipynb 抽成 .py 供 `colab exec` 联调 |
| `scripts/e2e_check.py` | PC 侧端到端验收（health→info→提交→出图→下载→WS） |

## 界面（Material 3 Expressive）

五个主页面：**生成 / 图库 / 速查 / 设置 / 聊天**，底部为 M3 Expressive 短导航栏；页面切换使用弹性位移+淡入动效。

- **生成**：Hero 状态区（一键连接 Colab）→ 提示词卡（负向可折叠、自动质量开关）→ 可折叠参数卡
  （步数/CFG/张数/采样器/尺寸/种子/LoRA）→ SplitButton 主操作（生成 + 随机种子重试/存模板）→ 波浪进度 + 结果大图。
- **图库**：服务器历史双列错落网格（按实际宽高比占位）→ 全屏查看器（多图翻页、浮动工具栏保存/分享/填回参数）。
- **速查**：Tag / 模板双模式，分类 Tab、中英文搜索、正/负向插入、常用片段、模板应用。
- **设置**：Colab 一键启动（生图 / AI 聊天模式、Anima / MOSS 模型选择、T4 / TPU v5e1、完整状态机 + 部署日志）、**外观**（跟随系统/浅色/深色 + 动态取色开关 + 品牌色板）、
  通知与保存、手动配对、服务器信息、使用说明、关于。
- **聊天**：一键部署 Qwen3.8-27B UD-Q3_K_XL，支持中文多轮对话、SSE 流式输出、思考状态、停止、重试、清空与本机记录恢复。

| 生成 | 图库 | 速查 | 设置 |
|---|---|---|---|
| ![生成](docs/screenshots/redesign/01-generate.png) | ![图库](docs/screenshots/redesign/03-gallery.png) | ![速查](docs/screenshots/redesign/05-explore-tags.png) | ![设置](docs/screenshots/redesign/07-settings.png) |

| 生成中 | 生成结果 | 全屏查看器 | 浅色主题 |
|---|---|---|---|
| ![生成中](docs/screenshots/redesign/13-generate-running.png) | ![生成结果](docs/screenshots/redesign/14-generate-result.png) | ![查看器](docs/screenshots/redesign/04-viewer.png) | ![浅色](docs/screenshots/redesign/09-light-generate.png) |

- 动态取色（Material You）对照：[15-dynamic-color.png](docs/screenshots/redesign/15-dynamic-color.png)；空态/错误态等 15 张主截图 + TPU 档位图见 [docs/screenshots/redesign/](docs/screenshots/redesign/)。
- 设计规范 [docs/DESIGN.md](docs/DESIGN.md) · Google 最新标准研究 [docs/design/m3-expressive-reference.md](docs/design/m3-expressive-reference.md) · 真机视觉 QA 报告 [docs/design/visual-qa.md](docs/design/visual-qa.md)。

## 手机端使用流程（一键模式，推荐）

1. **登录一次**：设置页「Colab 一键启动」→ 登录 Google（浏览器授权，回到 App 点「粘贴授权码完成登录」，把授权码粘进弹窗）。
2. **一键启动**：在设置页选择生图或 AI 聊天、模型和运行设备，点一键部署。App 自动复用/申请会话 → 执行
   `assets/colab_deploy.py` → 启动目标推理服务、网关与隧道 → 解析 PAIR 并完成配对。
   base 首次约 3-5 分钟；MOSS 需下载约 12GB，Qwen 需下载约 13.1GB 并编译 llama.cpp。进度和日志实时显示。
3. **使用**：生图模式回生成页写提示词；聊天模式打开底部「聊天」开始多轮对话。App 每 4 分钟发送心跳保活。
4. **切换**：在设置页改变运行模式后点切换按钮。同一 Colab 会话互斥运行两套推理服务，PAIR 与模型缓存复用。
5. **后台/通知**：会话期间前台服务常驻通知保活；出图完成自动下载到 App 本地并弹系统通知，
   点「保存」才写入系统相册（Pictures/AnimaColab）。不用时点「停止会话」释放。

> 一键模式协议移植自 Google 开源的 [google-colab-cli](https://github.com/googlecolab/google-colab-cli)：
> OAuth（installed-app client + PKCE）→ `colab.research.google.com/tun/m/assign` 申请 T4 / TPU v5e1 →
> `runtimeProxyInfo` → Jupyter kernel WebSocket 执行代码。手机需要能访问 Google（代理/VPN）。

## 备用：手动配对（笔记本模式）

1. **起服务端**：设置页「怎么用 → 导出备用笔记本」，把导出的 `anima_colab.ipynb` 上传 Google Drive 后用 Colab 打开 →「全部运行」。
   首次会装 ComfyUI + 下载 base 模型（约 5.3GB，3-5 分钟），跑完最后打印：
   ```
   PAIR: https://xxxx.trycloudflare.com|<token>
   ```
2. **配对**：App「设置 → 手动配对（备用）→ 粘贴配对信息」，长按粘贴整行 →「保存并连接」。
3. **生成**：写提示词 → 选参数 → 生成。base 1024² / 30 步 / CFG 4.5 在 T4 上约 70-90 秒，TPU v5e1 约 36 秒（首图多约 1 分钟编译）。
4. **看图**：生成完成直接显示；「图库」里能看到服务器历史，支持保存到相册 / 分享 / 参数填回。
5. **写提示词**：「速查」页有 288 个中文分类 Danbooru tag、10 套模板、常用片段与负向预设，点一下就插入。

## 开发

协作流程（分支 / PR / Review / 提交前检查）见 [CONTRIBUTING.md](CONTRIBUTING.md)；
发版节奏与步骤见 [RELEASING.md](RELEASING.md)（正式版最多每月一次）。
PR 与 Issue 模板在 [`.github/`](.github/)。CI 会自动跑服务端检查、App 单测并打包 debug APK。

```bash
scripts/build.sh            # 构建 debug APK
scripts/install.sh          # 手机连 adb 后安装并启动
scripts/build.sh release    # release（未签名）
```

视觉/交互验收（无需真实 Colab 会话，本地 mock 网关 + 真机自动截图）：

```bash
scripts/device_shots.sh --install --phase full          # 深/浅色、各页面状态截图 → docs/screenshots/redesign/
scripts/device_shots.sh --install --phase full --dim    # 同上，面板亮度压到 1（护 AMOLED，截图不受影响）
scripts/device_shots.sh --install --phase full --extras # 另拍键盘/弹窗/字体放大/横屏 → docs/screenshots/qa/
```

`--extras` 退出时会恢复面板亮度、字体缩放与旋转；横屏下速查页自动切成 compact 布局。

真机调试默认「熄屏 + 侧边栏镜像」——约定写在 [AGENTS.md](AGENTS.md)，原理与排错见
[docs/device-debug.md](docs/device-debug.md)：

```bash
scripts/dev.sh start                # 熄灭手机面板（设备保持唤醒），侧边栏/快照继续出帧
scripts/dev.sh shot .tmp/shot.jpg   # 面板熄灭也能取当前画面
scripts/dev.sh stop                 # 点亮面板，结束调试
```

需要独立 scrcpy 窗口（不经过侧边栏）时用 `scripts/scrcpy-off.sh`。

单元测试：

```bash
source scripts/env.sh && cd android && ./gradlew :app:testDebugUnitTest
```

## 服务端联调

本机没有 GPU/网络限制，服务端通过 Colab CLI 联调：

```bash
# 本机 oauth 需要代理（可选）
export HTTPS_PROXY=http://127.0.0.1:7890
colab new --gpu T4 -s anima
python3 scripts/extract_notebook.py colab/anima_colab.ipynb /tmp/anima_deploy.py
colab exec -s anima --timeout 1800 -f /tmp/anima_deploy.py
# 从笔记本输出拿 PAIR 后：
python3 scripts/e2e_check.py 'PAIR: https://...|token'
colab stop -s anima        # 用完释放
```

## 已知限制

- 免费版 Colab：约 90 分钟无操作会断（笔记本末尾 keepalive cell 维持活跃），单次会话有时长上限；
  会话结束后 `/content` 清空，模型要重新下载。
- 快速隧道 URL 每次会话都会变，需要重新粘贴 PAIR。
- T4 用 `--force-fp16`；TPU v5e1 用 `--bf16-unet` + 11 处 ComfyUI 设备补丁（实验档，固定 ComfyUI `v0.46.2`），首图需 JIT 编译约 1 分钟。
- TPU 的 kernel 不能 import torch；App 每次启动都会新建 kernel，避免 libtpu 被占住。
- Colab 平台禁止生成色情内容，只在云端跑正常内容。

## 许可

本项目代码以 **MIT** 许可发布，见 [LICENSE](LICENSE)。

运行时会下载 ComfyUI（GPL-3.0）与 Anima 模型权重；它们的许可和使用条款以各自仓库 / 模型页为准。
本仓库不包含这些第三方权重。
