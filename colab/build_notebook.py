#!/usr/bin/env python3
"""Build colab/anima_colab.ipynb from the gateway source + cell templates.

The notebook embeds colab/gateway.py verbatim (it must be self-contained on
Colab), so always rebuild after editing the gateway source.
"""
import json
from pathlib import Path

from model_catalog import load_catalog, validate_asset_references

ROOT = Path(__file__).resolve().parent.parent  # repo root
OUT = ROOT / "colab" / "anima_colab.ipynb"

gateway_source = (ROOT / "colab" / "gateway.py").read_text(encoding="utf-8")
assert "'''" not in gateway_source, "gateway.py must not contain triple single quotes"
catalog = load_catalog()
templates_asset = json.loads((ROOT / "android" / "app" / "src" / "main" / "assets" / "templates.json").read_text(encoding="utf-8"))
validate_asset_references(catalog, templates_asset)
catalog_source = (ROOT / "colab" / "model_catalog.py").read_text(encoding="utf-8")
assert "'''" not in catalog_source, "model_catalog.py must not contain triple single quotes"

MD_INTRO = r"""# Anima / MOSS / Qwen on Colab（手机独立方案服务端）

一键在 **免费 Colab** 上部署：ComfyUI + 按需选择的模型及依赖 + token 鉴权网关 + Cloudflare 快速隧道。
支持两种运行时：

| 运行时 | 精度 | 速度（1024² / 30 步） | 说明 |
|---|---|---|---|
| **T4 GPU**（默认） | fp16 | 约 70–90 秒 | 稳定档，`--force-fp16` |
| **TPU v5e1**（实验） | bf16 | 约 36 秒，首图多约 1 分钟编译 | 自动给 ComfyUI 打设备补丁 |

部署完成后会打印一行给你手机 App 用的配对信息：

```
PAIR: https://xxxx-xxxx.trycloudflare.com|<随机 token>
```

## 使用方法

1. 「运行时 → 更改运行时类型」选择 **T4 GPU** 或 **TPU v5e1**（免费账号可用；v6e1 通常没有配额）。
2. 点菜单 **运行时 → 全部运行**（或 `Ctrl+F9`），等待 8-15 分钟（首次下载模型约 5.3GB）。
3. 到最后会打印醒目输出块：长按复制 `PAIR:` 那一整行。
4. 打开 Anima App → 设置 → 粘贴配对信息 → 保存 → 测试连接 → 生成图片。

## 说明

- 默认下载 `anima-base-v1.0` + Qwen3 文本编码器 + Qwen VAE；App 可在启动前选择 MOSS-Image-SFT（T4）或其他具有完整下载配置的模型，共享依赖不会重复下载。
- 独立聊天：设置 `ANIMA_DEPLOY_TARGET=chat` 时部署 Qwen3.8-27B UD-Q3_K_XL + llama.cpp（仅 T4，约 13.1GB）；生图与聊天互斥切换，模型缓存和 PAIR 复用。备用 notebook 默认 `image`。
- 笔记本可重复运行（幂等）：已存在的 ComfyUI / llama.cpp / 模型 / 隧道 / token 都会复用，不重复下载。
- 下载中途断掉也安全：`.part` 文件会续传，重跑对应 cell 即可。
- **TPU 模式**：部署脚本会给 ComfyUI 打 11 处 TPU 设备补丁，并固定到验证过的版本
  `v0.46.2`；Jupyter kernel 不能 import torch（会占住 TPU），请从新打开的 notebook 直接 Run all。
  若日志出现 `TPU is already in use`，用「运行时 → 断开并删除运行时」清掉进程后重试。
- **建议**：`文件 → 保存副本` 保存到 Google Drive，下次直接打开 Run all，不用重新找链接。
- 免费 Colab 会话有效期 1-3 小时（受额度限制），断线后重跑会生成新的 PAIR，App 需重新粘贴。
- 服务端仅在 VM 内运行；token 每次新会话随机生成。请只生成合规内容（遵守 Colab 内容政策）。
"""

MD_STEPS = r"""## 部署步骤（全部运行即可，无需改代码）

| 步骤 | 内容 | 首次耗时 |
|---|---|---|
| 1 | 环境检查（T4 / TPU v5e1 / 磁盘） | 秒级 |
| 2 | 克隆 ComfyUI + 安装依赖 + 下载所选模型及依赖（默认约 5.3GB） | 5-10 分钟 |
| 3 | 启动 ComfyUI（T4 `--force-fp16`；TPU 打补丁 + `--bf16-unet`） | 20-60 秒 |
| 4 | 启动 token 网关（127.0.0.1:8081） | 2 秒 |
| 5 | 启动 cloudflared 快速隧道并打印 `PAIR` | 10-40 秒 |

**TPU 三条硬约束**：① TPU 只归一个进程，kernel 里不能 import torch；
② 精度只能用 bf16，不能用 `--force-fp16`；③ 换分辨率会触发重新编译，首图明显慢。

**聊天模式**：`ANIMA_DEPLOY_TARGET=chat` 时步骤 2 改为编译 llama.cpp、下载 Qwen GGUF 并启动聊天；
仅支持 T4。App 一键模式会自动注入目标，备用 notebook 可在公共配置 cell 修改目标。

最后的「保活」cell 会一直循环打印心跳，这是正常的——它让免费会话不被判定闲置。
"""

CODE_HELPERS = r'''# =============================================================================
# 步骤 0：公共配置与工具函数（Run all 时最先执行，不要单独跳过）
# =============================================================================
import importlib.util
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

CONTENT = Path("/content")
COMFY = CONTENT / "ComfyUI"
COMFY_URL = "http://127.0.0.1:8188"
LLAMA = CONTENT / "llama.cpp"
LLAMA_SERVER = LLAMA / "build" / "bin" / "llama-server"
LLAMA_URL = "http://127.0.0.1:8000"
LLAMA_LOG = CONTENT / "llama.log"
LLAMA_CPP_TAG = "b10430"
GATEWAY_URL = "http://127.0.0.1:8081"
TOKEN_FILE = CONTENT / "anima_token.txt"
PAIR_FILE = CONTENT / "anima_pair.txt"
RUNTIME_STATE = CONTENT / "anima_runtime.json"
COMFY_LOG = CONTENT / "comfy.log"
GATEWAY_LOG = CONTENT / "gateway.log"
TUNNEL_LOG = CONTENT / "cloudflared.log"
CLOUDFLARED = CONTENT / "cloudflared"
GATEWAY_PY = CONTENT / "anima_gateway.py"

# 同一版本同时覆盖 Anima 与 MOSS 原生节点；TPU 还需重测 11 处设备补丁。
COMFY_T4_TAG = "v0.46.2"
COMFY_TPU_TAG = "v0.46.2"

CLOUDFLARED_URL = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/"
    "cloudflared-linux-amd64"
)


def log(message):
    # "[deploy]" prefix is what the App's kernel-output parser looks for.
    print("[deploy] %s %s" % (time.strftime("%H:%M:%S"), message), flush=True)


def tail(path, lines=30):
    try:
        data = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "(no log: %s)" % path
    return "\n".join(data[-lines:])


def run(command, timeout=None, check=True):
    if isinstance(command, str):
        printable = command
    else:
        printable = " ".join(str(part) for part in command)
    log("+ " + printable)
    proc = subprocess.run(
        command,
        shell=isinstance(command, str),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
    )
    output = proc.stdout or ""
    if check and proc.returncode != 0:
        print(output[-4000:])
        raise RuntimeError(
            "命令失败（exit %d）：%s\n已下载/已安装的部分会保留，重跑本 cell 即可（幂等续传）。"
            % (proc.returncode, printable)
        )
    return proc


def http_json(url, token=None, data=None, timeout=10.0):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    body = None if data is None else json.dumps(data).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, headers=headers, method="POST" if body is not None else "GET"
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def http_status(url, token=None, timeout=5.0):
    headers = {}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read()
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except Exception:
        return None


def wait_until(description, probe, timeout, interval=2.0):
    log("等待 " + description + " ...")
    deadline = time.time() + timeout
    while time.time() < deadline:
        if probe():
            log("就绪: " + description)
            return True
        time.sleep(interval)
    return False


def pid_of(pattern):
    proc = subprocess.run(
        ["pgrep", "-f", pattern], stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True,
    )
    return [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]


def kill_matching(pattern):
    pids = pid_of(pattern)
    if not pids:
        return
    log("结束旧进程: %s (%s)" % (pattern, " ".join(pids)))
    subprocess.run(["kill", "-9"] + pids, check=False)
    time.sleep(1)


def write_runtime_state(status):
    payload = {
        "target": REQUESTED_TARGET,
        "status": status,
        "models": REQUESTED_MODEL_IDS,
        "updatedAt": int(time.time()),
    }
    temporary = RUNTIME_STATE.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, RUNTIME_STATE)


def artifact_destination(artifact):
    root = CONTENT if artifact.get("root") == "content" else COMFY / "models"
    return root / artifact["subdirectory"] / artifact["filename"]


def free_vram_gb():
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=15,
        )
        return float(proc.stdout.strip().splitlines()[0]) / 1024.0
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return 0.0
'''
CODE_HELPERS += "\n" + catalog_source
CODE_HELPERS += "\nMODEL_CATALOG = " + repr(catalog) + "\n"
CODE_HELPERS += '''\nREQUESTED_TARGET = os.environ.get("ANIMA_DEPLOY_TARGET", "image").strip().lower()\nif REQUESTED_TARGET not in TARGETS:\n    raise RuntimeError("ANIMA_DEPLOY_TARGET 只能是 image / chat，实际：%r" % REQUESTED_TARGET)\nDEFAULT_MODEL_IDS = "[\\"base\\"]" if REQUESTED_TARGET == "image" else "[\\"qwen3.8-27b\\"]"\nREQUESTED_MODEL_IDS = json.loads(os.environ.get("ANIMA_MODEL_IDS", DEFAULT_MODEL_IDS))\n'''

CODE_ENV = r'''# =============================================================================
# 步骤 1/4：环境检查（T4 GPU 或 TPU v5e1）
# =============================================================================
print("=" * 70)
print("步骤 1/4：检查 Colab 运行环境（T4 GPU / TPU v5e1）")
print("=" * 70)


def _module_installed(name):
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _nvidia_gpu():
    """返回 (name, vram_gb)；没有 GPU 时返回 None。不 import torch。"""
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total",
             "--format=csv,noheader,nounits"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    parts = [part.strip() for part in proc.stdout.strip().splitlines()[0].split(",")]
    try:
        return parts[0], float(parts[1]) / 1024.0
    except (IndexError, ValueError):
        return None


def _tpu_present():
    # 不 import torch：torch_tpu 只查模块元数据；Colab TPU 还会设这些环境变量。
    if _module_installed("torch_tpu"):
        return True
    return any(os.environ.get(key) for key in (
        "TPU_NAME", "TPU_WORKER_ID", "COLAB_TPU_ADDR", "LIBTPU_INIT_ARGS",
    ))


def _kernel_has_libtpu():
    """kernel 自己 import 过 torch 会映射 libtpu.so，之后 ComfyUI 抢不到 TPU。"""
    try:
        maps = Path("/proc/self/maps").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return "libtpu" in maps


def detect_accelerator():
    override = os.environ.get("ANIMA_ACCELERATOR", "").strip().lower()
    if override not in ("", "auto", "t4", "tpu"):
        raise RuntimeError("ANIMA_ACCELERATOR 只能是 t4 / tpu / auto，实际：%r" % override)
    gpu = _nvidia_gpu()
    tpu = _tpu_present()
    if override == "t4":
        if gpu is None:
            raise RuntimeError(
                "App 请求 T4，但当前运行时没有 GPU。"
                "请「运行时 → 更改运行时类型 → T4 GPU」后重试。"
            )
        return "t4", gpu[0], gpu[1]
    if override == "tpu":
        if not tpu:
            raise RuntimeError(
                "App 请求 TPU，但当前运行时不是 TPU（找不到 torch_tpu / TPU 环境变量）。"
                "请「运行时 → 更改运行时类型 → TPU v5e1」后重试。"
            )
        return "tpu", "TPU v5e1", 16.0
    if gpu is not None:
        return "t4", gpu[0], gpu[1]
    if tpu:
        return "tpu", "TPU v5e1", 16.0
    raise RuntimeError(
        "没有检测到加速卡：既没有 nvidia-smi（GPU），也没有 torch_tpu/TPU 环境变量。"
        "请在「运行时 → 更改运行时类型」选择 T4 GPU 或 TPU v5e1。"
    )


ACCELERATOR, DEVICE_LABEL, VRAM_GB = detect_accelerator()
COMFY_REF = COMFY_TPU_TAG if ACCELERATOR == "tpu" else COMFY_T4_TAG
if ACCELERATOR == "tpu":
    log("设备: %s（bf16；TPU 只归一个进程）" % DEVICE_LABEL)
    if _kernel_has_libtpu():
        raise RuntimeError(
            "当前 kernel 已加载 libtpu（torch 被 import 过），ComfyUI 会报 "
            "「TPU is already in use」。请「运行时 → 断开并删除运行时」后重新 Run all。"
        )
else:
    log("GPU: %s / 显存 %.1f GB" % (DEVICE_LABEL, VRAM_GB))
    if "T4" not in DEVICE_LABEL:
        log("提示: T4 是验证过的档位；其它 GPU 用 fp16 通常也能跑。")

if REQUESTED_TARGET == "chat" and len(REQUESTED_MODEL_IDS) != 1:
    raise RuntimeError("聊天模式每次只能启动一个模型")
MODELS = select_artifacts(MODEL_CATALOG, REQUESTED_MODEL_IDS, ACCELERATOR, REQUESTED_TARGET)
MODEL_BYTES = sum(item["minBytes"] for item in MODELS)
RUNTIME_RESERVE = 8 * 1024 ** 3 if REQUESTED_TARGET == "chat" else 6 * 1024 ** 3
REQUIRED_DISK = max(12 * 1024 ** 3, MODEL_BYTES + RUNTIME_RESERVE)
write_runtime_state("switching")
log("部署目标: %s；模型: %s" % (REQUESTED_TARGET, ", ".join(REQUESTED_MODEL_IDS)))
usage = shutil.disk_usage(CONTENT)
log("磁盘 /content: 共 %.1f GB，可用 %.1f GB" % (usage.total / 1024 ** 3, usage.free / 1024 ** 3))
if usage.free < REQUIRED_DISK:
    raise RuntimeError(
        "/content 可用空间不足：所选模型和运行环境约需 %.1f GB（当前 %.1f GB）。"
        "请减少模型或重新启动运行时后重试。"
        % (REQUIRED_DISK / 1024 ** 3, usage.free / 1024 ** 3)
    )
log("环境检查通过（%s）" % DEVICE_LABEL)
'''

CODE_CLONE = r'''# =============================================================================
# 步骤 2/4-A：ComfyUI 本体 + Python 依赖（幂等：已存在则跳过）
# =============================================================================
print("=" * 70)
print("步骤 2/4-A：安装 ComfyUI（git clone + pip 依赖）")
print("=" * 70)


def _comfy_version():
    try:
        text = (COMFY / "comfyui_version.py").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    return match.group(1) if match else ""


COMFY_REF_MARKER = COMFY / ".anima_comfy_ref"


def _checkout_comfy_ref():
    wanted = COMFY_REF.lstrip("v")
    current = _comfy_version()
    marker = ""
    try:
        marker = COMFY_REF_MARKER.read_text(encoding="utf-8").strip()
    except OSError:
        pass
    if current == wanted and marker == COMFY_REF:
        log("ComfyUI 已固定在验证版本 %s" % COMFY_REF)
        return
    log("固定使用 ComfyUI %s（当前 %s），切换中…" % (COMFY_REF, current or "未知"))
    run(["git", "-C", str(COMFY), "fetch", "--depth", "1",
         "origin", "tag", COMFY_REF], timeout=300)
    run(["git", "-C", str(COMFY), "checkout", "-f", COMFY_REF], timeout=120)
    COMFY_REF_MARKER.write_text(COMFY_REF, encoding="utf-8")
    log("ComfyUI 已切换到 %s" % COMFY_REF)


if (COMFY / "main.py").exists():
    log("ComfyUI 已存在，跳过 git clone: %s" % COMFY)
    _checkout_comfy_ref()
else:
    if COMFY.exists():
        shutil.rmtree(COMFY, ignore_errors=True)
    last_error = None
    for attempt in range(1, 4):
        try:
            command = ["git", "clone", "--depth", "1", "--branch", COMFY_REF,
                       "https://github.com/comfyanonymous/ComfyUI.git", str(COMFY)]
            run(command, timeout=600)
            last_error = None
            break
        except Exception as exc:
            last_error = exc
            log("git clone 第 %d/3 次失败: %r" % (attempt, exc))
            shutil.rmtree(COMFY, ignore_errors=True)
            time.sleep(5 * attempt)
    if last_error is not None:
        raise RuntimeError(
            "git clone 连续 3 次失败（Colab 访问 GitHub 异常）。稍后重跑本 cell 即可：%r"
            % (last_error,)
        )
    COMFY_REF_MARKER.write_text(COMFY_REF, encoding="utf-8")
    log("ComfyUI 克隆完成")


def _write_tpu_requirements():
    """TPU 镜像自带配对的 torch/torch_tpu，装 requirements 时必须跳过 torch 三件套。"""
    kept = []
    for line in (COMFY / "requirements.txt").read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            kept.append(line)
            continue
        pkg = re.split(r"[=<>!~\[ ;]", stripped)[0].lower()
        if pkg in ("torch", "torchvision", "torchaudio"):
            continue
        kept.append(line)
    path = CONTENT / "requirements_tpu.txt"
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    return path


deps_marker = COMFY / (".anima_deps_ok_tpu" if ACCELERATOR == "tpu" else ".anima_deps_ok")
marker_value = ""
if deps_marker.exists():
    marker_value = deps_marker.read_text(encoding="utf-8", errors="replace").strip()
deps_ready = deps_marker.exists() and marker_value == COMFY_REF
if deps_ready:
    log("Python 依赖已装过，跳过 pip install")
else:
    if ACCELERATOR == "tpu":
        log("安装 ComfyUI 依赖（TPU：跳过 torch/torchvision/torchaudio，保留镜像配对版本）...")
        requirements = _write_tpu_requirements()
    else:
        log("安装 ComfyUI 依赖（1-3 分钟，镜像自带 torch 不会重装）...")
        requirements = COMFY / "requirements.txt"
    run(
        [sys.executable, "-m", "pip", "install", "-q", "--no-input",
         "-r", str(requirements)],
        timeout=1200,
    )
    deps_marker.write_text(COMFY_REF, encoding="utf-8")
    log("依赖安装完成")

try:
    import aiohttp
    log("aiohttp 可用: %s" % aiohttp.__version__)
except Exception:
    log("aiohttp 缺失，安装中 ...")
    run([sys.executable, "-m", "pip", "install", "-q", "--no-input", "aiohttp"], timeout=300)
    import aiohttp
    log("aiohttp 已安装: %s" % aiohttp.__version__)
'''

CODE_MODELS = r'''# =============================================================================
# 步骤 2/4-B：按模型目录下载所选权重及依赖（幂等 + 断点续传）
# =============================================================================
print("=" * 70)
print("步骤 2/4-B：下载模型（约 %.2f GB；已存在则跳过）" % (MODEL_BYTES / 1024 ** 3))
print("=" * 70)


def download(url, dest, min_bytes, retries=3):
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size >= min_bytes:
        log("已存在，跳过: %s (%.2f GB)" % (dest.name, dest.stat().st_size / 1024 ** 3))
        return dest
    if dest.exists():
        log("已有文件不完整，删除后重下: %s" % dest.name)
        dest.unlink()
    part = dest.with_name(dest.name + ".part")
    error_log = CONTENT / (dest.name + ".curl.log")
    for attempt in range(1, retries + 1):
        start = part.stat().st_size if part.exists() else 0
        log("下载 %s（第 %d/%d 次尝试，从 %.2f GB 续传）"
            % (dest.name, attempt, retries, start / 1024 ** 3))
        with open(error_log, "wb") as err_handle:
            proc = subprocess.Popen(
                ["curl", "-L", "--fail", "--retry", "2", "--retry-delay", "3",
                 "-C", "-", "-o", str(part), url],
                stdout=subprocess.DEVNULL, stderr=err_handle,
            )
            last_report = 0.0
            while proc.poll() is None:
                time.sleep(5)
                now = time.time()
                size = part.stat().st_size if part.exists() else 0
                if now - last_report >= 15:
                    last_report = now
                    log("  ... %s: %.2f GB / 约 %.2f GB"
                        % (dest.name, size / 1024 ** 3, min_bytes / 1024 ** 3))
        if part.exists() and part.stat().st_size >= min_bytes:
            os.replace(part, dest)
            log("下载完成: %s (%.2f GB)" % (dest.name, dest.stat().st_size / 1024 ** 3))
            return dest
        log("本次下载未完成（第 %d 次），保留 .part 稍后续传重试" % attempt)
        if error_log.exists():
            print(tail(error_log, 8))
        time.sleep(5 * attempt)
    raise RuntimeError(
        "模型下载失败: %s。已下载部分保留在 %s，重跑本 cell 会继续续传。"
        % (dest.name, part)
    )


for artifact in MODELS:
    download(
        artifact["url"],
        artifact_destination(artifact),
        artifact["minBytes"],
    )
log("所选模型的 %d 个文件全部就绪" % len(MODELS))
'''

CODE_COMFY = r'''# =============================================================================
# 步骤 2/4-C：启动 ComfyUI（T4: --force-fp16 / TPU: 打设备补丁 + --bf16-unet）
# =============================================================================
print("=" * 70)
print("步骤 2/4-C：启动 ComfyUI（%s）"
      % ("TPU bf16" if ACCELERATOR == "tpu" else "T4 fp16"))
print("=" * 70)

TPU_HELPER = """def is_tpu():
    return torch.accelerator.is_available() and torch.accelerator.current_accelerator().type == "tpu"

"""

TPU_PATCHES = [
    # 设备选择
    ("""def get_torch_device():
    global cpu_state""",
     TPU_HELPER + """def get_torch_device():
    global cpu_state"""),
    ("""        if is_intel_xpu():
            return torch.device("xpu", torch.xpu.current_device())""",
     """        if is_tpu():
            return torch.device("tpu")
        elif is_intel_xpu():
            return torch.device("xpu", torch.xpu.current_device())"""),
    ("""        elif is_intel_xpu():
            for i in range(torch.xpu.device_count()):
                devices.append(torch.device("xpu", i))""",
     """        elif is_tpu():
            for i in range(torch.accelerator.device_count()):
                devices.append(torch.device("tpu", i))
        elif is_intel_xpu():
            for i in range(torch.xpu.device_count()):
                devices.append(torch.device("xpu", i))"""),
    # 显存统计
    ("""        if is_intel_xpu():
            stats = torch.xpu.memory_stats(dev)
            mem_reserved = stats['reserved_bytes.all.current']
            mem_total_xpu = torch.xpu.get_device_properties(dev).total_memory""",
     """        if is_tpu():
            mem_total_torch = torch.accelerator.memory_reserved()
            _, mem_total = torch.accelerator.get_memory_info(dev)
        elif is_intel_xpu():
            stats = torch.xpu.memory_stats(dev)
            mem_reserved = stats['reserved_bytes.all.current']
            mem_total_xpu = torch.xpu.get_device_properties(dev).total_memory"""),
    ("""        if is_intel_xpu():
            stats = torch.xpu.memory_stats(dev)
            mem_active = stats['active_bytes.all.current']""",
     """        if is_tpu():
            mem_active = torch.accelerator.memory_allocated()
            mem_reserved = torch.accelerator.memory_reserved()
            mem_free_tpu, _ = torch.accelerator.get_memory_info(dev)
            mem_free_torch = mem_reserved - mem_active
            mem_free_total = mem_free_tpu + mem_free_torch
        elif is_intel_xpu():
            stats = torch.xpu.memory_stats(dev)
            mem_active = stats['active_bytes.all.current']"""),
    # 设备名与切换（torch.tpu.* 是内部接口，用户代码直接调会抛错）
    ("""        elif device.type == "xpu":
            return "{} {}".format(device, torch.xpu.get_device_name(device))""",
     """        elif device.type == "tpu":
            return "{}".format(device.type)
        elif device.type == "xpu":
            return "{} {}".format(device, torch.xpu.get_device_name(device))"""),
    ("""    if is_device_cuda(device):
        torch.cuda.set_device(device)
    elif is_device_xpu(device):
        torch.xpu.set_device(device)""",
     """    if is_tpu():
        torch.accelerator.set_device_index(device)
    elif is_device_cuda(device):
        torch.cuda.set_device(device)
    elif is_device_xpu(device):
        torch.xpu.set_device(device)"""),
    # 精度策略：TPU 只吃 bf16
    ("""def should_use_fp16(device=None, model_params=0, prioritize_performance=True, manual_cast=False):
    if device is not None:
        if is_device_cpu(device):
            return False
""",
     """def should_use_fp16(device=None, model_params=0, prioritize_performance=True, manual_cast=False):
    if device is not None:
        if is_device_cpu(device):
            return False

    if is_tpu():
        return False
"""),
    ("""    if is_intel_xpu():
        return torch.xpu.is_bf16_supported()""",
     """    if is_tpu():
        return True

    if is_intel_xpu():
        return torch.xpu.is_bf16_supported()"""),
    # 同步与缓存
    ("""def synchronize():
    if cpu_mode():
        return
    if is_intel_xpu():""",
     """def synchronize():
    if cpu_mode():
        return
    if is_tpu():
        torch.accelerator.synchronize()
    elif is_intel_xpu():"""),
    ("""    if cpu_state == CPUState.MPS:
        torch.mps.empty_cache()
    elif is_intel_xpu():""",
     """    if cpu_state == CPUState.MPS:
        torch.mps.empty_cache()
    elif is_tpu():
        torch.accelerator.empty_cache()
    elif is_intel_xpu():"""),
]


def patch_model_management_tpu():
    path = COMFY / "comfy" / "model_management.py"
    source = path.read_text(encoding="utf-8")
    if "def is_tpu(" in source:
        log("TPU 设备补丁已存在，跳过")
        return
    patched = source
    for index, (old, new) in enumerate(TPU_PATCHES, 1):
        if old not in patched:
            raise RuntimeError(
                "TPU 设备补丁第 %d/%d 处锚点缺失：ComfyUI %s 与补丁不匹配。"
                "TPU 模式固定使用 %s；请删除 /content/ComfyUI 后重跑，"
                "或「运行时 → 断开并删除运行时」再 Run all。"
                % (index, len(TPU_PATCHES), _comfy_version() or "未知", COMFY_TPU_TAG)
            )
        patched = patched.replace(old, new, 1)
    path.write_text(patched, encoding="utf-8")
    # 只编译、不 import：kernel import torch 会占住 TPU。
    run([sys.executable, "-m", "py_compile", str(path)], timeout=60)
    shutil.rmtree(COMFY / "comfy" / "__pycache__", ignore_errors=True)
    log("已给 comfy/model_management.py 打上 %d 处 TPU 设备补丁"
        % len(TPU_PATCHES))


def comfy_ready():
    return http_status(COMFY_URL + "/object_info", timeout=3.0) == 200


def comfy_device_name():
    try:
        stats = http_json(COMFY_URL + "/system_stats", timeout=10)
        devices = stats.get("devices") or []
        if devices and isinstance(devices[0], dict):
            return str(devices[0].get("name") or "")
    except Exception:
        pass
    return ""


def comfy_mismatch():
    current = comfy_device_name().lower()
    if ACCELERATOR == "tpu":
        return "tpu" not in current
    return "tpu" in current


kill_matching("llama-server")
if comfy_ready() and not comfy_mismatch():
    log("ComfyUI 已在运行，跳过启动")
else:
    if comfy_ready():
        log("现有 ComfyUI 设备与本次 %s 不匹配，重启服务…" % DEVICE_LABEL)
    kill_matching("main.py --listen")
    if ACCELERATOR == "tpu":
        patch_model_management_tpu()
    flags = ["--bf16-unet"] if ACCELERATOR == "tpu" else ["--force-fp16"]
    log("后台启动 ComfyUI（%s，日志 %s）..."
        % ("bf16" if ACCELERATOR == "tpu" else "fp16", COMFY_LOG))
    log_handle = open(COMFY_LOG, "ab")
    subprocess.Popen(
        [sys.executable, "main.py", "--listen", "127.0.0.1", "--port", "8188"] + flags,
        cwd=str(COMFY),
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    timeout = 360 if ACCELERATOR == "tpu" else 240
    if not wait_until("ComfyUI 就绪（/object_info 返回 200）", comfy_ready, timeout=timeout):
        log_text = tail(COMFY_LOG, 60)
        print(log_text)
        if ACCELERATOR == "tpu" and "TPU is already in use" in log_text:
            raise RuntimeError(
                "TPU 被其它进程占用（见上方日志）。请「运行时 → 断开并删除运行时」后重新 Run all。"
            )
        raise RuntimeError(
            "ComfyUI 启动超时（见上方日志）。常见原因：模型缺失 / 显存不足 / 端口占用。"
            "修复后重跑本 cell。"
        )
    log("ComfyUI 已就绪: " + COMFY_URL)

try:
    stats = http_json(COMFY_URL + "/system_stats", timeout=15)
    system = stats.get("system", {})
    log("ComfyUI %s / python %s / torch %s"
        % (system.get("comfyui_version", "?"),
           system.get("python_version", "?"),
           system.get("pytorch_version", "?")))
    devices = stats.get("devices") or []
    if devices and isinstance(devices[0], dict):
        log("ComfyUI 计算设备: %s" % devices[0].get("name"))
except Exception as exc:
    log("读取 /system_stats 失败（不影响出图）: %r" % (exc,))

if "moss-sft" in REQUESTED_MODEL_IDS:
    object_info = http_json(COMFY_URL + "/object_info", timeout=30)
    required_nodes = {"CLIPLoader", "UNETLoader", "VAELoader", "EmptyFlux2LatentImage",
                      "SkipLayerGuidanceDiTSimple", "KSampler"}
    missing_nodes = sorted(required_nodes - set(object_info))
    if missing_nodes:
        raise RuntimeError(
            "当前 ComfyUI 缺少 MOSS 原生节点：%s。请重新部署到验证版本 %s。"
            % (", ".join(missing_nodes), COMFY_REF)
        )
    log("MOSS 原生节点检查通过")
write_runtime_state("ready")
'''

CODE_CHAT = r'''# =============================================================================
# 聊天模式：编译 llama.cpp + 启动 Qwen3.8（T4 CUDA，按需切换）
# =============================================================================
LLAMA_TAG_MARKER = CONTENT / ".anima_llama_cpp_tag"


def install_llama_cpp():
    installed_tag = ""
    if LLAMA_TAG_MARKER.exists():
        installed_tag = LLAMA_TAG_MARKER.read_text(encoding="utf-8").strip()
    if LLAMA_SERVER.exists() and installed_tag == LLAMA_CPP_TAG:
        log("llama.cpp 已就绪: %s" % LLAMA_CPP_TAG)
        return
    if not (LLAMA / ".git").exists():
        if LLAMA.exists():
            shutil.rmtree(LLAMA, ignore_errors=True)
        run(["git", "clone", "--depth", "1", "--branch", LLAMA_CPP_TAG,
             "https://github.com/ggml-org/llama.cpp.git", str(LLAMA)], timeout=600)
    else:
        run(["git", "-C", str(LLAMA), "fetch", "--depth", "1",
             "origin", "tag", LLAMA_CPP_TAG], timeout=300)
    run(["git", "-C", str(LLAMA), "checkout", "-f", LLAMA_CPP_TAG], timeout=120)
    log("编译 llama.cpp %s（T4 / sm_75，首次约需数分钟）..." % LLAMA_CPP_TAG)
    run([
        "cmake", "-S", str(LLAMA), "-B", str(LLAMA / "build"),
        "-DGGML_CUDA=ON", "-DCMAKE_CUDA_ARCHITECTURES=75",
        "-DCMAKE_BUILD_TYPE=Release", "-DLLAMA_BUILD_TESTS=OFF",
        "-DLLAMA_BUILD_EXAMPLES=OFF",
    ], timeout=600)
    run(["cmake", "--build", str(LLAMA / "build"), "--config", "Release",
         "--target", "llama-server", "-j2"], timeout=1800)
    if not LLAMA_SERVER.exists():
        raise RuntimeError("llama.cpp 编译结束但未找到 llama-server，请查看上方构建日志")
    LLAMA_TAG_MARKER.write_text(LLAMA_CPP_TAG, encoding="utf-8")
    log("llama.cpp 编译完成")


def llama_ready():
    return http_status(LLAMA_URL + "/health", timeout=3.0) == 200


def start_llama_with_fallback(model_path, defaults):
    free_gb = free_vram_gb()
    if free_gb >= 13.0:
        candidates = [999, 48, 32, 24, 16]
    elif free_gb >= 9.0:
        candidates = [48, 32, 24, 16, 8]
    else:
        candidates = [32, 24, 16, 8, 0]
    log("当前空闲显存约 %.1f GB；GPU 分层候选: %s" % (free_gb, candidates))
    last_log = ""
    for layers in candidates:
        kill_matching("llama-server")
        command = [
            str(LLAMA_SERVER),
            "--model", str(model_path),
            "--alias", "qwen3.8-27b",
            "--host", "127.0.0.1", "--port", "8000",
            "--n-gpu-layers", str(layers),
            "--ctx-size", str(defaults["context"]),
            "--parallel", "1",
            "--cache-type-k", "q8_0", "--cache-type-v", "q8_0",
            "--flash-attn", "on", "--jinja",
            "--temp", str(defaults["temperature"]),
            "--top-p", str(defaults["topP"]),
            "--top-k", str(defaults["topK"]),
            "--min-p", str(defaults["minP"]),
        ]
        log("启动 Qwen3.8（GPU layers=%s，日志 %s）" % (layers, LLAMA_LOG))
        with open(LLAMA_LOG, "ab") as log_handle:
            proc = subprocess.Popen(
                command, stdout=log_handle, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        deadline = time.time() + 600
        while time.time() < deadline:
            if llama_ready():
                log("Qwen3.8 聊天服务已就绪: %s" % LLAMA_URL)
                write_runtime_state("ready")
                return
            if proc.poll() is not None:
                last_log = tail(LLAMA_LOG, 50)
                lower = last_log.lower()
                if any(marker in lower for marker in (
                    "out of memory", "failed to allocate", "cudamalloc", "cuda error",
                )):
                    log("GPU layers=%s 显存不足，减少分层后重试" % layers)
                    break
                print(last_log)
                raise RuntimeError("llama-server 启动失败（见上方日志）")
            time.sleep(3)
        else:
            kill_matching("llama-server")
            print(tail(LLAMA_LOG, 50))
            raise RuntimeError("Qwen3.8 启动超时；模型可能仍在加载，请查看 llama.log 后重试")
    print(last_log)
    raise RuntimeError("所有 GPU 分层档位均未启动成功；请重启会话释放显存后重试")


kill_matching("main.py --listen")
try:
    import aiohttp
except ImportError:
    run([sys.executable, "-m", "pip", "install", "-q", "--no-input", "aiohttp"], timeout=300)
install_llama_cpp()
chat_profile = model_by_id(MODEL_CATALOG, REQUESTED_MODEL_IDS[0], "chat")
chat_artifact = next(item for item in chat_profile["artifacts"] if item["role"] == "model")
start_llama_with_fallback(artifact_destination(chat_artifact), chat_profile["defaults"])
'''


CODE_GATEWAY_HEAD = r'''# =============================================================================
# 步骤 3/4：写入网关并启动（随机 token 鉴权，只暴露 App 需要的接口）
# =============================================================================
print("=" * 70)
print("步骤 3/4：启动 token 鉴权网关（127.0.0.1:8081）")
print("=" * 70)

'''
CODE_GATEWAY_TAIL = r'''
import hashlib

GATEWAY_PY.write_text(GATEWAY_SRC, encoding="utf-8")
gateway_hash = hashlib.sha256(GATEWAY_SRC.encode("utf-8")).hexdigest()
log("网关源码已写入: %s (%d bytes, sha256 %s)"
    % (GATEWAY_PY, len(GATEWAY_SRC), gateway_hash[:12]))

# token：同一会话内重复运行会复用，避免已配对的 App 失效；新会话重新生成。
token = ""
if TOKEN_FILE.exists():
    token = TOKEN_FILE.read_text(encoding="utf-8").strip()
if not token:
    token = secrets.token_urlsafe(24)
    TOKEN_FILE.write_text(token, encoding="utf-8")
    os.chmod(TOKEN_FILE, 0o600)
log("token 已就绪（%d 字符，保存在 %s，不打印）" % (len(token), TOKEN_FILE))


def gateway_ready():
    try:
        payload = http_json(GATEWAY_URL + "/anima/v1/health", token=token, timeout=4.0)
        ready_field = "chat" if REQUESTED_TARGET == "chat" else "comfy"
        return (payload.get(ready_field) is True
                and payload.get("mode") == REQUESTED_TARGET
                and payload.get("status") == "ready")
    except Exception:
        return False


hash_file = CONTENT / ".anima_gateway_hash"
previous_hash = hash_file.read_text(encoding="utf-8").strip() if hash_file.exists() else ""

if gateway_ready() and previous_hash == gateway_hash:
    log("网关已在运行（token 与源码一致），跳过启动")
else:
    if gateway_ready():
        log("网关源码已更新，重启网关加载新代码")
    kill_matching("anima_gateway.py")
    log_handle = open(GATEWAY_LOG, "ab")
    gateway_env = dict(os.environ)
    gateway_env["ANIMA_ACCELERATOR"] = ACCELERATOR
    gateway_env["ANIMA_DEVICE_LABEL"] = DEVICE_LABEL
    subprocess.Popen(
        [sys.executable, str(GATEWAY_PY), "--token", token, "--port", "8081",
         "--comfy", COMFY_URL, "--comfy-root", str(COMFY),
         "--llama", LLAMA_URL, "--runtime-state", str(RUNTIME_STATE)],
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        env=gateway_env,
    )
    if not wait_until("本地网关 /anima/v1/health comfy=true", gateway_ready, timeout=60):
        print(tail(GATEWAY_LOG, 30))
        raise RuntimeError("网关启动失败（见上方 gateway.log）。修复后重跑本 cell。")
    hash_file.write_text(gateway_hash, encoding="utf-8")
    log("网关已就绪: %s（%s）" % (GATEWAY_URL, DEVICE_LABEL))
'''
CODE_GATEWAY = (
    CODE_GATEWAY_HEAD
    + "GATEWAY_SRC = " + "r" + chr(39) * 3 + "\n"
    + gateway_source
    + chr(39) * 3 + "\n"
    + CODE_GATEWAY_TAIL
)

CODE_TUNNEL = r'''# =============================================================================
# 步骤 4/4：安装 cloudflared + 启动快速隧道 + 打印 PAIR 配对信息
# =============================================================================
print("=" * 70)
print("步骤 4/4：启动 Cloudflare 快速隧道（公网访问入口）")
print("=" * 70)


def install_cloudflared():
    if CLOUDFLARED.exists() and CLOUDFLARED.stat().st_size > 10 * 1024 * 1024:
        log("cloudflared 已存在，跳过下载")
        return
    part = CLOUDFLARED.with_name("cloudflared.part")
    for attempt in range(1, 4):
        log("下载 cloudflared（第 %d/3 次）..." % attempt)
        proc = run(
            ["curl", "-L", "--fail", "--retry", "2", "-o", str(part), CLOUDFLARED_URL],
            check=False, timeout=300,
        )
        if proc.returncode == 0 and part.exists() and part.stat().st_size > 10 * 1024 * 1024:
            os.replace(part, CLOUDFLARED)
            os.chmod(CLOUDFLARED, 0o755)
            log("cloudflared 安装完成")
            return
        time.sleep(3 * attempt)
    raise RuntimeError(
        "cloudflared 下载失败（GitHub 访问异常）。重跑本 cell 重试；"
        "多次失败请检查 Colab 网络。"
    )


install_cloudflared()
run([str(CLOUDFLARED), "--version"], check=False)


def tunnel_url():
    try:
        text = TUNNEL_LOG.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    matches = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", text)
    return matches[-1] if matches else None


def public_ready(url):
    try:
        payload = http_json(url + "/anima/v1/health", token=token, timeout=8.0)
        ready_field = "chat" if REQUESTED_TARGET == "chat" else "comfy"
        return (payload.get("ok") is True and payload.get(ready_field) is True
                and payload.get("mode") == REQUESTED_TARGET)
    except Exception:
        return False


def stop_tunnel():
    kill_matching("cloudflared tunnel")
    time.sleep(1)


def start_tunnel(protocol=None):
    stop_tunnel()
    if TUNNEL_LOG.exists():
        TUNNEL_LOG.unlink()
    command = [str(CLOUDFLARED), "tunnel", "--url", GATEWAY_URL, "--no-autoupdate"]
    if protocol:
        command += ["--protocol", protocol]
    log("启动 cloudflared 快速隧道（protocol=%s）..." % (protocol or "quic"))
    log_handle = open(TUNNEL_LOG, "ab")
    subprocess.Popen(
        command, stdout=log_handle, stderr=subprocess.STDOUT, start_new_session=True
    )
    deadline = time.time() + 120
    while time.time() < deadline:
        url = tunnel_url()
        if url:
            return url
        time.sleep(2)
    return None


url = None
existing = tunnel_url()
if existing and pid_of("cloudflared tunnel"):
    if public_ready(existing):
        url = existing
        log("复用已在运行的隧道: " + url)
    else:
        log("旧隧道已不可用，重新创建")
if url is None:
    url = start_tunnel()
if url is None:
    print(tail(TUNNEL_LOG, 30))
    log("QUIC 未拿到 URL，改用 HTTP/2 重试 ...")
    url = start_tunnel("http2")
if url is None:
    print(tail(TUNNEL_LOG, 30))
    raise RuntimeError(
        "cloudflared 没有返回 trycloudflare.com URL（见上方日志）。"
        "重跑本 cell 会重新创建隧道；多次失败请把日志发给 Lead。"
    )
log("隧道 URL: " + url)

if not wait_until(
    "公网 /anima/v1/health 可达（经 Cloudflare 边缘）",
    lambda: public_ready(url),
    timeout=180,
):
    print(tail(TUNNEL_LOG, 30))
    raise RuntimeError(
        "隧道已建立但公网健康检查不通（Cloudflare 边缘未就绪或被网络限制）。"
        "稍等 1 分钟后重跑本 cell；仍失败请把日志发给 Lead。"
    )

pair = url + "|" + token
PAIR_FILE.write_text(pair + "\n", encoding="utf-8")
os.chmod(PAIR_FILE, 0o600)

print("")
print("=" * 72)
print("  ✅ Anima Colab 服务端已就绪（%s + %s + 网关 + Cloudflare 隧道）"
      % (DEVICE_LABEL, "Qwen3.8 聊天" if REQUESTED_TARGET == "chat" else "ComfyUI 生图"))
print("=" * 72)
print("")
print("PAIR: " + pair)
print("")
print("手机端操作：")
print("  1. 打开 Anima App → 右上角设置 → 「粘贴配对信息」")
print("  2. 粘贴上面整行（从 PAIR: 到 token 结尾）→ 保存")
if REQUESTED_TARGET == "chat":
    print("  3. 点「测试连接」，显示在线后打开底部「聊天」")
else:
    print("  3. 点「测试连接」，显示在线后回主页输入提示词生成")
if REQUESTED_TARGET == "chat":
    print("  4. 打开 App 底部「聊天」即可开始多轮对话")
elif ACCELERATOR == "tpu":
    print("  4. 首张图会先编译约 1 分钟；之后 1024x1024 / 30 步约 36 秒")
else:
    print("  4. base 1024x1024 / 30 步约需 65-90 秒")
print("")
print("注意：")
print("  - 保持本 Colab 页面/App 打开，免费会话约 1-3 小时（受额度限制）。")
print("  - 断开后重新打开本 notebook →「全部运行」，会生成新的 PAIR（新 token + 新 URL），")
print("    App 需要重新粘贴。")
print("  - 建议把本 notebook 保存到 Google Drive（文件 → 保存副本），下次打开直接 Run all。")
if ACCELERATOR == "tpu":
    print("  - TPU 模式：kernel 不能 import torch；若报 'TPU is already in use'，")
    print("    请「运行时 → 断开并删除运行时」后重新 Run all。")
print("  - 只想再抄一次 PAIR：单独运行下面的「查看 PAIR / 状态」cell。")
print("=" * 72)
'''

CODE_STATUS = r'''# =============================================================================
# 查看 PAIR / 状态（可单独运行，不影响服务）
# =============================================================================
print("=" * 72)
if PAIR_FILE.exists():
    print("PAIR: " + PAIR_FILE.read_text(encoding="utf-8").strip())
else:
    print("还没有 PAIR：请先按顺序运行前面的部署 cell。")
print("=" * 72)

token_now = TOKEN_FILE.read_text(encoding="utf-8").strip() if TOKEN_FILE.exists() else ""
health = {}
try:
    health = http_json(GATEWAY_URL + "/anima/v1/health", token=token_now, timeout=8)
    print("本地网关: " + json.dumps(health, ensure_ascii=False))
    print("计算设备: %s" % health.get("device"))
except Exception as exc:
    print("本地网关不可用: %r（重跑前面的部署 cell）" % (exc,))
if health.get("comfy"):
    try:
        info = http_json(GATEWAY_URL + "/anima/v1/info", token=token_now, timeout=30)
        print("已装 unet: " + ", ".join(item["name"] for item in info.get("unets", [])))
    except Exception as exc:
        print("/info 读取失败: %r" % (exc,))
elif health.get("chat"):
    print("Qwen 聊天服务: 已就绪")
if PAIR_FILE.exists():
    public_url = PAIR_FILE.read_text(encoding="utf-8").strip().split("|")[0]
    print("公网健康: HTTP %s" % http_status(public_url + "/anima/v1/health",
                                          token=token_now, timeout=10))
'''

CODE_KEEPALIVE = r'''# =============================================================================
# 保活 cell：每 60 秒打印心跳，防止 Colab 把会话判定为闲置而回收
# 这个 cell 会一直运行，属正常现象；停止/关闭页面不影响已在后台运行的 ComfyUI。
# =============================================================================
from datetime import datetime

print("保活已启动（每 60 秒一次心跳）。只要本页保持打开，服务就可用。")
while True:
    time.sleep(60)
    print("[keepalive] %s 服务仍在运行，PAIR 见「查看 PAIR / 状态」。" 
          % datetime.now().strftime("%H:%M:%S"), flush=True)
'''

def _only_target(target, source):
    compile(source, "colab/%s-cell.py" % target, "exec")
    return 'if REQUESTED_TARGET == "%s":\n    exec(%r, globals())\n' % (target, source)


CODE_CLONE = _only_target("image", CODE_CLONE)
CODE_COMFY = _only_target("image", CODE_COMFY)
CODE_CHAT = _only_target("chat", CODE_CHAT)

cells = [
    {"type": "markdown", "source": MD_INTRO},
    {"type": "markdown", "source": MD_STEPS},
    {"type": "code", "source": CODE_HELPERS},
    {"type": "code", "source": CODE_ENV},
    {"type": "code", "source": CODE_CLONE},
    {"type": "code", "source": CODE_MODELS},
    {"type": "code", "source": CODE_COMFY},
    {"type": "code", "source": CODE_CHAT},
    {"type": "code", "source": CODE_GATEWAY},
    {"type": "code", "source": CODE_TUNNEL},
    {"type": "code", "source": CODE_STATUS},
    {"type": "code", "source": CODE_KEEPALIVE, "tags": ["keepalive"]},
]

notebook = {
    "nbformat": 4,
    "nbformat_minor": 5,
    "metadata": {
        "colab": {"provenance": [], "gpuType": "T4"},
        "kernelspec": {"name": "python3", "display_name": "Python 3"},
        "language_info": {"name": "python"},
    },
    "cells": [],
}
for index, cell in enumerate(cells):
    entry = {
        "id": "anima-%02d" % index,
        "cell_type": cell["type"],
        "metadata": {},
        "source": cell["source"],
    }
    if cell["type"] == "code":
        entry.update({"execution_count": None, "outputs": []})
        if cell.get("tags"):
            entry["metadata"]["tags"] = cell["tags"]
    notebook["cells"].append(entry)

OUT.write_text(json.dumps(notebook, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
print("wrote %s (%d cells, %d bytes)" % (OUT, len(cells), OUT.stat().st_size))

# ---------------------------------------------------------------------------
# Single-file deploy script for the App "one-key" flow: exactly the same code
# cells as the notebook (minus status/keepalive), sent as one execute_request
# to a Colab kernel. Self-contained: the gateway source is already inlined.
# ---------------------------------------------------------------------------
deploy_header = '''#!/usr/bin/env python3
"""Anima Colab dual-mode one-file deployment script (runs inside the Colab kernel).

Self-contained: downloads the selected artifacts, starts ComfyUI for image mode
or llama.cpp for chat mode, then starts the token gateway and Cloudflare tunnel.

    PAIR: https://<random>.trycloudflare.com|<token>

The App injects ANIMA_ACCELERATOR=t4|tpu, ANIMA_DEPLOY_TARGET=image|chat and
ANIMA_MODEL_IDS. Image mode defaults to base and supports T4/TPU; chat mode runs
Qwen3.8-27B GGUF on T4. Runtime and model incompatibilities fail before download.
The two inference services are switched in place while model caches and PAIR are
reused. Re-running is idempotent and resumes partial downloads.

How the App uses it:
    POST /api/kernels -> WS /api/kernels/<id>/channels -> execute_request with
    this file's source -> stream stdout -> regex the "PAIR:" line.
"""
'''
deploy_bodies = [
    cell["source"].rstrip()
    for cell in cells[2:10]
    if cell["type"] == "code"
]
deploy_text = deploy_header + "\n" + "\n\n".join(deploy_bodies) + "\n"
compile(deploy_text, "colab/deploy_script.py", "exec")
DEPLOY_OUT = ROOT / "colab" / "deploy_script.py"
DEPLOY_OUT.write_text(deploy_text, encoding="utf-8")
print("wrote %s (%d bytes)" % (DEPLOY_OUT, DEPLOY_OUT.stat().st_size))

# App 的内置资产必须与服务端模板同步，否则「一键模式」会跑旧脚本。
ASSETS = ROOT / "android" / "app" / "src" / "main" / "assets"
if ASSETS.is_dir():
    (ASSETS / "anima_colab.ipynb").write_text(
        OUT.read_text(encoding="utf-8"), encoding="utf-8")
    (ASSETS / "colab_deploy.py").write_text(deploy_text, encoding="utf-8")
    (ASSETS / "models.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("synced Android assets: colab_deploy.py + anima_colab.ipynb + models.json")
