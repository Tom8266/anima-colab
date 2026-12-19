# Anima / MOSS / Qwen × Colab 使用说明（手机端独立方案）

本文面向**使用者**（手机党）：把 Colab 变成自己的 Anima / MOSS 出图服务器或 Qwen 聊天服务器，App 通过 Cloudflare
快速隧道连接，不依赖电脑、不需要搬 ComfyUI 前端。生图支持 T4 GPU 或 TPU v5e1；MOSS 与 Qwen 聊天首版使用 T4。

- 服务端实现：`colab/deploy_script.py`（App 一键部署载荷）、`colab/anima_colab.ipynb`（备用一键 notebook）、`colab/gateway.py`（token 鉴权网关）
- 契约：`docs/contract.md`（App ⇄ 网关 ⇄ ComfyUI，接口以它为准）
- 联调证据：`colab/TESTING.md`

## 0. 两种使用方式

| 方式 | 适用 | 操作 |
|---|---|---|
| **App 一键模式（推荐，v2）** | 日常使用 | App 设置页选择 **T4 GPU / TPU v5e1** → 点「一键启动 Colab」→ App 自动登录 Google、申请/复用会话、在 kernel 里执行 `deploy_script.py`（`colab/deploy_script.py`）、自动解析 PAIR 并连接。首次约 3-5 分钟（TPU 4-6 分钟），之后复用已部署 VM 约 10-20 秒。用户**不需要**打开 Colab 网页或复制任何东西。 |
| **notebook 手动模式（备用）** | 调试 / 没有一键功能的旧版 App | 手机浏览器打开 `colab/anima_colab.ipynb` → 运行时选 T4 GPU 或 TPU v5e1 → 全部运行 → 长按复制 `PAIR:` 行 → App 设置粘贴。 |

本文第 2、3 节讲手动模式；一键模式的协议/实现细节见
[`../colab/PHONE_BOOTSTRAP.md`](../colab/PHONE_BOOTSTRAP.md)。

## 0.1 MOSS 生图与 Qwen 聊天

### MOSS-Image-SFT（T4）

1. 设置页「运行模式」选 **生图**，运行设备选 **T4 GPU**。
2. 在模型列表勾选 **MOSS-Image-SFT**，点一键启动；已有会话时点 **切换到生图**。
3. 回生成页选择 MOSS。默认 25 步 / CFG 2.5 / `er_sde` / `simple`，支持自然语言长提示词，也可把官方 JSON Layout 粘到正向提示词。
4. 首次下载 DiT int8 + Qwen3.5-9B W4A8 + FLUX.2 small VAE，约 12GB；默认分辨率 1024×1024，也提供约 1MP 的横图与竖图。

### Qwen3.8-27B 独立聊天（T4）

1. 设置页「运行模式」选 **AI 聊天**，选择 Qwen3.8-27B 后点一键部署；也可直接到底部「聊天」页点部署入口。
2. 首次需下载约 13.1GB 的 UD-Q3_K_XL GGUF 并编译 llama.cpp。服务就绪后即可多轮对话、流式查看回答、停止、重试或清空；最近对话保存在手机本机。
3. 初始上下文为 4K，生图与聊天按模式互斥运行。切换时复用同一 Colab 会话、PAIR 和已经下载的文件，不需要重新配对或重下另一模型。
4. 当前是 TPU 会话时，App 会在确认后停止该会话并改用 T4 部署聊天。

备用 notebook 默认 `ANIMA_DEPLOY_TARGET=image`。手工使用时可在公共配置 cell 顶部设置
`os.environ["ANIMA_DEPLOY_TARGET"] = "chat"`（或 `"image"`），再全部运行；聊天可用
`os.environ["ANIMA_MODEL_IDS"] = '["qwen3.8-27b"]'` 指定模型。

## 1. 原理（30 秒版）

```
手机 Anima App ──HTTPS/WSS──> xxx.trycloudflare.com（Cloudflare 快速隧道）──> Colab VM
                                                    ├─ gateway.py  127.0.0.1:8081（Bearer token 鉴权）
                                                    ├─ ComfyUI     127.0.0.1:8188（Anima / MOSS 生图）
                                                    └─ llama.cpp   127.0.0.1:8000（Qwen3.8 聊天）
```

- ComfyUI 只监听 VM 本机，公网只暴露带 token 的网关；网关只放行 App 需要的接口。
- 每次会话 token 随机生成（`secrets.token_urlsafe(24)`），不写死、不进日志。
- 默认下载 3 个文件：`anima-base-v1.0.safetensors`（3.9G）+ `qwen_3_06b_base.safetensors`（1.2G）
  + `qwen_image_vae.safetensors`（243M），共约 5.3GB。
- T4 用 fp16（`--force-fp16`）；TPU v5e1 用 bf16（`--bf16-unet`，部署时自动打 11 处 ComfyUI 设备补丁）。

## 2. 第一次使用（电脑或手机浏览器都行）

1. **准备 notebook**
   - 方式 A：把 `colab/anima_colab.ipynb` 上传到自己的 Google Drive；
   - 方式 B：在 Colab 里 `文件 → 上传笔记本` 选择该文件。
   - 建议方式 A：以后每次直接打开，无需再次上传。
2. **确认运行时**：`运行时 → 更改运行时类型`：
   - **T4 GPU**（默认，稳定档，免费版可用）；
   - **TPU v5e1**（实验档，比 T4 快约 2 倍；免费账号可用，v6e1 通常没有配额）。
   - TPU 模式请从新打开的 notebook 直接「全部运行」；不要在 kernel 里手动 `import torch`，否则 ComfyUI 抢不到 TPU。
3. **全部运行**：菜单 `运行时 → 全部运行`（或 `Ctrl+F9`）。
   - 首次约 8-15 分钟：克隆 ComfyUI、装依赖、下载 5.3GB 模型、启动服务、建隧道。
   - 每个 cell 都有中文进度输出；下载中断没关系，重跑对应 cell 会续传。
4. **复制 PAIR**：全部运行到最后，会打印一个醒目输出块，其中一行：

   ```
   PAIR: https://xxxx-xxxx.trycloudflare.com|<token>
   ```

   长按/选中复制**整行**（包含 `PAIR:` 前缀也可以，App 会解析）。

> 手机浏览器操作 Colab 时，建议「请求桌面版网站」，菜单更完整；Colab App 也可以。

## 3. 手机 App 配对

1. 打开 Anima App → 右上角设置 → **「粘贴配对信息」**。
2. 粘贴整行 `PAIR: ...` → 保存。
3. 点 **「测试连接」**：成功即显示在线（会带出设备 Tesla T4 或 TPU v5e1 / 已装模型）。
4. 回主页输入提示词生成。base 1024×1024 / 30 步 / CFG 4.5：T4 约 **65-90 秒**，TPU 约 **36 秒**（首图多约 1 分钟 JIT 编译）。

## 4. 会话与保活

- **App 一键模式**：App 在 Ready 后每 4 分钟向 kernel 发一条 `print('[app] keepalive')`
  心跳；点「停止会话」会删 kernel 并 unassign（释放配额）。日常不要手动 unassign。
- **notebook 备用模式**：最后一个 cell 是保活循环（每 60 秒心跳），保持页面打开即可。

- 免费版限制：
  - 不执行代码约 90 分钟会被回收；保活 cell 就是为此存在。
  - 单次会话总时长通常 1-3 小时（受免费额度/资源池影响），到点会断开。
  - `colab usage` 显示的 compute units 为 0 属于免费账号正常现象，不影响开 T4。
- 想再次查看 PAIR：单独运行 notebook 里的「查看 PAIR / 状态」cell。

## 5. 断线后怎么办（最常见）

1. 重新打开同一个 notebook（Drive 里的副本）。
2. 确认运行时类型还是原来的 T4 / TPU v5e1，`运行时 → 全部运行`。
3. 等它重新部署（**模型会重新下载**，因为 `/content` 是临时的；约 5-10 分钟）。
4. 会打印**新的 PAIR**（新 URL + 新 token）→ App 里重新粘贴即可。

> 想更快：Colab 付费版会话更久、可用 `colab drivemount` 把模型放 Drive 持久化；v1 未内置。

## 6. 常见问题

| 现象 | 原因 / 处理 |
|---|---|
| 某 cell 报 `torch 不可用` / `没有检测到 GPU` | 运行时类型不是 GPU，且也没检测到 TPU。`运行时 → 更改运行时类型` 选 T4 GPU 或 TPU v5e1，再「全部运行」。 |
| TPU 日志出现 `TPU is already in use` | kernel 或旧进程占着 TPU。用「运行时 → 断开并删除运行时」清掉进程，重新打开 notebook 全部运行。 |
| TPU 首张图很慢 | 正常：SDPA/JIT 首次编译。1024² 约多 1 分钟；1080×2400 实测约多 5 分钟。换分辨率会重新编译。 |
| TPU 模式报补丁锚点缺失 | ComfyUI 版本与补丁不匹配。TPU 模式会固定 `v0.46.2`；删除 `/content/ComfyUI` 后重跑即可。 |
| `colab exec` 报 `TimeoutError: Timeout waiting for reply` | 大文件下载超出 CLI 等待时间，**VM 仍在继续下载**。重跑即可，`.part` 续传。 |
| 模型下载反复失败 | Colab 访问 HF 抖动。重跑对应 cell；代码内已自动重试 3 次并保留 `.part`。 |
| cloudflared 下载/启动失败 | 代码会自动重试并自动从 QUIC 切 HTTP/2；还失败就重跑第 4 步 cell。日志：`/content/cloudflared.log`。 |
| 打印了 URL 但手机连不上（1033 / 502） | 隧道边缘还没就绪，notebook 会自己轮询到通为止；若手快复制了旧 URL，等 1 分钟重新运行「步骤 4/4」cell。 |
| App 测试连接 401 | token 过期（会话重建过）。重新复制当前 PAIR 整行粘贴。 |
| ComfyUI 启动超时 | 看 cell 输出的 `/content/comfy.log` 尾部：常见是模型没下完（重跑步骤 2/4-B）或显存被别的进程占用（重启运行时）。 |
| 出图卡住 / 超过 3 分钟没结果 | 手机端取消后 `POST /anima/v1/interrupt`，或重连 WS；服务端 `GET /anima/v1/queue` 可看排队。 |
| 生成很慢 | T4 上 base 30 步 CFG 4.5 约 65-90 秒属正常；App 端别把超时设太短。 |
| 想换模型（turbo/aesthetic/MOSS） | 启动前在设置页选择具有下载配置的模型；其他变体可手工放入 ComfyUI。`/anima/v1/info` 会告诉 App 实际可用模型，扩展方法见 `colab/README.md`。 |
| 聊天启动慢或失败 | 首次包含 13.1GB 下载和 llama.cpp 编译；查看 `/content/llama.log`。显存不足时脚本会减少 GPU 分层重试，仍失败则重启会话释放显存。 |

## 7. 安全与合规

- 公网只暴露网关 `8081`，ComfyUI `8188` 与 llama.cpp `8000` 仅监听 `127.0.0.1`；所有业务接口都必须
  `Authorization: Bearer <token>`，只有 `/anima/v1/health` 免 token（不泄露模型信息）。
- token 每次新会话随机生成，只出现在 notebook 最终输出和 `/content/anima_token.txt`（600 权限），
  不会写进网关/ComfyUI 日志。
- 隧道 URL 与 token 等同于服务器密码，**不要发到公开群/仓库**。
- Colab 禁止色情等违规内容，违规会导致封号；请只生成合规内容。

## 8. 开发者：本地联调（不需要打开浏览器）

```bash
# 1) 建会话（免费版可 T4 或 TPU v5e1；注意同一时间只保留一个会话）
colab new --gpu T4 -s anima
colab new --tpu v5e1 -s anima-tpu   # 验证 TPU 时

# 2) 把 notebook 抽成线性 Python 脚本（跳过保活 cell；发现 IPython magic 会报错）
python3 scripts/extract_notebook.py colab/anima_colab.ipynb /tmp/anima_deploy.py

# 3) 在 VM 上部署（幂等，可重复执行；下载超时属正常）
colab exec -s anima --timeout 1800 -f /tmp/anima_deploy.py
colab exec -s anima-tpu --timeout 1800 -f /tmp/anima_deploy.py  # TPU

# 4) 取 PAIR（脚本会自动打印；也可单独 exec 查看）
```

联调验收（契约 §8 第 1 段）用 `colab/TESTING.md` 里的命令/脚本；真实 App E2E 由 App 侧完成。
用完由负责人执行 `colab stop -s anima` 释放会话。

> 注意：本开发机 `oauth2.googleapis.com` 直连可能超时导致 colab CLI token 刷新失败，
> 可给 CLI 加 `HTTPS_PROXY=http://127.0.0.1:7890`（本机代理）后执行。
> 本机访问 huggingface.co 也可能超时——模型只在 Colab VM 内下载。
