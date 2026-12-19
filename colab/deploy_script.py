#!/usr/bin/env python3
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

# =============================================================================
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

"""Validation and deployment selection for the shared Anima model catalog."""
import json
from pathlib import Path


TARGETS = ("image", "chat")


def load_catalog(path=None):
    source = Path(path) if path is not None else Path(__file__).with_name("model_catalog.json")
    catalog = json.loads(source.read_text(encoding="utf-8"))
    validate_catalog(catalog)
    return catalog


def _validate_artifacts(model):
    roles = set()
    for artifact in model.get("artifacts") or []:
        role = artifact.get("role", "")
        filename = artifact.get("filename", "")
        subdirectory = artifact.get("subdirectory", "")
        if not role or not filename or not subdirectory:
            raise ValueError("模型 %s 存在不完整的 artifact" % model.get("id"))
        if role in roles:
            raise ValueError("模型 %s 的 artifact role 重复: %s" % (model.get("id"), role))
        roles.add(role)
        if artifact.get("url") and artifact.get("minBytes", 0) <= 0:
            raise ValueError("可下载 artifact 必须提供 minBytes: %s" % filename)
        if artifact.get("root", "comfy") not in ("comfy", "content"):
            raise ValueError("模型 %s 的 artifact root 无效" % model.get("id"))
    if model.get("deployable", True) and "model" not in roles:
        raise ValueError("可部署模型 %s 缺少主模型 artifact" % model.get("id"))


def _validate_common(model, ids):
    if not isinstance(model, dict):
        raise ValueError("模型条目必须是对象")
    model_id = model.get("id", "")
    if not model_id or model_id in ids:
        raise ValueError("模型 ID 缺失或重复: %r" % model_id)
    ids.add(model_id)
    supported = model.get("accelerators") or []
    if not supported or any(item not in ("t4", "tpu") for item in supported):
        raise ValueError("模型 %s 缺少有效加速卡配置" % model_id)
    _validate_artifacts(model)
    return model_id


def validate_catalog(catalog):
    if not isinstance(catalog, dict) or catalog.get("version") != 2:
        raise ValueError("模型目录 version 必须为 2")
    workflows = catalog.get("workflows")
    models = catalog.get("models")
    chat_models = catalog.get("chatModels", [])
    if (not isinstance(workflows, list) or not workflows or not isinstance(models, list)
            or not models or not isinstance(chat_models, list)):
        raise ValueError("模型目录必须包含 workflows、models 和有效的 chatModels")
    workflow_ids = [item.get("id") for item in workflows if isinstance(item, dict)]
    if len(workflow_ids) != len(workflows) or len(set(workflow_ids)) != len(workflow_ids):
        raise ValueError("工作流 ID 缺失或重复")
    ids = set()
    recommended = 0
    for model in models:
        model_id = _validate_common(model, ids)
        if model.get("workflowId") not in workflow_ids:
            raise ValueError("模型 %s 引用了未知工作流" % model_id)
        recommended += 1 if model.get("recommended") else 0
        defaults = model.get("defaults") or {}
        for field in ("steps", "cfg", "sampler", "scheduler", "denoise", "sizes"):
            if field not in defaults:
                raise ValueError("模型 %s 缺少 defaults.%s" % (model_id, field))
        if defaults["steps"] < 1 or not defaults["sizes"]:
            raise ValueError("模型 %s 的默认步数或尺寸无效" % model_id)
    if recommended != 1:
        raise ValueError("模型目录必须且只能有一个推荐模型")
    if "generic" not in ids:
        raise ValueError("模型目录必须包含 generic")

    chat_ids = set()
    chat_recommended = 0
    for model in chat_models:
        model_id = _validate_common(model, chat_ids)
        if model.get("runtime") != "llama_cpp":
            raise ValueError("聊天模型 %s 的 runtime 必须为 llama_cpp" % model_id)
        defaults = model.get("defaults") or {}
        for field in ("context", "maxOutput", "temperature", "topP", "topK", "minP"):
            if field not in defaults:
                raise ValueError("聊天模型 %s 缺少 defaults.%s" % (model_id, field))
        if (defaults["context"] < 1024 or defaults["maxOutput"] < 1
                or defaults["maxOutput"] >= defaults["context"]):
            raise ValueError("聊天模型 %s 的上下文或输出长度无效" % model_id)
        chat_recommended += 1 if model.get("recommended") else 0
    if chat_models and chat_recommended != 1:
        raise ValueError("聊天模型目录必须且只能有一个推荐模型")
    return True


def validate_asset_references(catalog, templates):
    model_ids = {item["id"] for item in catalog.get("models", [])}
    negative_ids = {item.get("id") for item in templates.get("negativePresets", [])}
    for model in catalog.get("models", []):
        negative = (model.get("promptPolicy") or {}).get("negativePreset", "")
        if negative and negative not in negative_ids:
            raise ValueError("模型 %s 引用了未知负向预设 %s" % (model["id"], negative))
    for template in templates.get("templates", []):
        model_id = template.get("model")
        if model_id and model_id not in model_ids:
            raise ValueError("模板 %s 引用了未知模型 %s" % (template.get("id"), model_id))
    return True


def model_by_id(catalog, model_id, target="image"):
    key = "models" if target == "image" else "chatModels" if target == "chat" else ""
    if not key:
        raise ValueError("未知部署目标: %s" % target)
    return next((item for item in catalog.get(key, []) if item.get("id") == model_id), None)


def select_artifacts(catalog, model_ids, accelerator, target="image"):
    """Resolve downloadable artifacts, rejecting unknown or incomplete profiles."""
    validate_catalog(catalog)
    if target not in TARGETS:
        raise ValueError("未知部署目标: %s" % target)
    if not isinstance(model_ids, list) or not model_ids:
        raise ValueError("至少选择一个要部署的模型")
    selected = []
    seen_models = set()
    for model_id in model_ids:
        if not isinstance(model_id, str) or not model_id or model_id in seen_models:
            raise ValueError("模型 ID 为空或重复: %r" % model_id)
        seen_models.add(model_id)
        model = model_by_id(catalog, model_id, target)
        if model is None or not model.get("deployable", True):
            raise ValueError("未知或不可部署的模型: %s" % model_id)
        supported = model.get("accelerators") or []
        if supported and accelerator not in supported:
            raise ValueError("模型 %s 不支持当前加速卡 %s" % (model_id, accelerator))
        artifacts = model.get("artifacts") or []
        if not any(item.get("role") == "model" for item in artifacts):
            raise ValueError("模型 %s 未配置主模型下载" % model_id)
        missing = [item.get("filename", item.get("role", "未知文件"))
                   for item in artifacts if not item.get("url")]
        if missing:
            raise ValueError("模型 %s 缺少下载地址（%s）" % (model_id, "、".join(missing)))
        for artifact in artifacts:
            key = (artifact.get("root", "comfy"), artifact["subdirectory"], artifact["filename"])
            if any((item.get("root", "comfy"), item["subdirectory"], item["filename"]) == key
                   for item in selected):
                continue
            selected.append(dict(artifact))
    return selected

MODEL_CATALOG = {'version': 2, 'workflows': [{'id': 'anima-qwen-v1', 'display': 'Anima UNET + Qwen 文本编码器'}, {'id': 'moss-image-v1', 'display': 'MOSS-Image + Qwen3.5 文本编码器 + FLUX.2 VAE'}], 'models': [{'id': 'base', 'display': 'Base v1.0', 'desc': '未精修底座，30-50 步 / CFG 4-5，必须加质量标签，画风上限最高', 'workflowId': 'anima-qwen-v1', 'recommended': True, 'accelerators': ['t4', 'tpu'], 'model': {'kind': 'unet', 'filename': 'anima-base-v1.0.safetensors', 'aliases': ['anima-base-v1.0', 'anima-base']}, 'artifacts': [{'role': 'model', 'kind': 'unet', 'subdirectory': 'diffusion_models', 'filename': 'anima-base-v1.0.safetensors', 'url': 'https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/diffusion_models/anima-base-v1.0.safetensors', 'minBytes': 3500000000}, {'role': 'textEncoder', 'kind': 'textEncoder', 'subdirectory': 'text_encoders', 'filename': 'qwen_3_06b_base.safetensors', 'url': 'https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/text_encoders/qwen_3_06b_base.safetensors', 'minBytes': 1000000000}, {'role': 'vae', 'kind': 'vae', 'subdirectory': 'vae', 'filename': 'qwen_image_vae.safetensors', 'url': 'https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/vae/qwen_image_vae.safetensors', 'minBytes': 200000000}], 'defaults': {'steps': 30, 'cfg': 4.5, 'sampler': 'er_sde', 'scheduler': 'simple', 'denoise': 1.0, 'sizes': [[1024, 1024], [832, 1216], [1216, 832]]}, 'promptPolicy': {'qualityPositive': 'masterpiece, best quality', 'negativePreset': 'base', 'autoQuality': True, 'autoNegative': True}, 'capabilities': {'negativePrompt': True, 'modelOnlyLora': True}}, {'id': 'aesthetic', 'display': 'Aesthetic v1.1', 'desc': '高质量微调，20-30 步 / CFG 4-4.5，默认出图最好看；不要加质量标签、负向不用 score_*', 'workflowId': 'anima-qwen-v1', 'accelerators': ['t4', 'tpu'], 'model': {'kind': 'unet', 'filename': 'anima-aesthetic-v1.1.safetensors', 'aliases': ['anima-aesthetic-v1.1', 'anima-aesthetic']}, 'artifacts': [{'role': 'model', 'kind': 'unet', 'subdirectory': 'diffusion_models', 'filename': 'anima-aesthetic-v1.1.safetensors', 'url': '', 'minBytes': 0}, {'role': 'textEncoder', 'kind': 'textEncoder', 'subdirectory': 'text_encoders', 'filename': 'qwen_3_06b_base.safetensors', 'url': 'https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/text_encoders/qwen_3_06b_base.safetensors', 'minBytes': 1000000000}, {'role': 'vae', 'kind': 'vae', 'subdirectory': 'vae', 'filename': 'qwen_image_vae.safetensors', 'url': 'https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/vae/qwen_image_vae.safetensors', 'minBytes': 200000000}], 'defaults': {'steps': 30, 'cfg': 4.5, 'sampler': 'er_sde', 'scheduler': 'simple', 'denoise': 1.0, 'sizes': [[1024, 1024], [832, 1216], [1216, 832]]}, 'promptPolicy': {'qualityPositive': '', 'negativePreset': 'aesthetic', 'autoQuality': False, 'autoNegative': True}, 'capabilities': {'negativePrompt': True, 'modelOnlyLora': True}}, {'id': 'turbo', 'display': 'Turbo v1.1', 'desc': '步数蒸馏版，12 步 / CFG 1.0，速度最快；CFG 1 下负向提示词无效', 'workflowId': 'anima-qwen-v1', 'accelerators': ['t4', 'tpu'], 'model': {'kind': 'unet', 'filename': 'anima-turbo-v1.1.safetensors', 'aliases': ['anima-turbo-v1.1', 'anima-turbo']}, 'artifacts': [{'role': 'model', 'kind': 'unet', 'subdirectory': 'diffusion_models', 'filename': 'anima-turbo-v1.1.safetensors', 'url': '', 'minBytes': 0}, {'role': 'textEncoder', 'kind': 'textEncoder', 'subdirectory': 'text_encoders', 'filename': 'qwen_3_06b_base.safetensors', 'url': 'https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/text_encoders/qwen_3_06b_base.safetensors', 'minBytes': 1000000000}, {'role': 'vae', 'kind': 'vae', 'subdirectory': 'vae', 'filename': 'qwen_image_vae.safetensors', 'url': 'https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/vae/qwen_image_vae.safetensors', 'minBytes': 200000000}], 'defaults': {'steps': 12, 'cfg': 1.0, 'sampler': 'euler', 'scheduler': 'simple', 'denoise': 1.0, 'sizes': [[1024, 1024], [832, 1216], [1216, 832]]}, 'promptPolicy': {'qualityPositive': 'masterpiece, best quality', 'negativePreset': 'turbo', 'autoQuality': False, 'autoNegative': True}, 'capabilities': {'negativePrompt': True, 'modelOnlyLora': True}}, {'id': 'kirazuri', 'display': 'Anima Kirazuri v4', 'desc': '全量重训（截止 2026-06），30-50 步 / CFG 4-5（官方例图 4.0），新番角色首选；可加 very aesthetic；挂 Turbo LoRA 时 12 步 / CFG 1', 'workflowId': 'anima-qwen-v1', 'deployable': False, 'accelerators': ['t4', 'tpu'], 'model': {'kind': 'unet', 'filename': '', 'aliases': ['kirazuri']}, 'artifacts': [{'role': 'textEncoder', 'kind': 'textEncoder', 'subdirectory': 'text_encoders', 'filename': 'qwen_3_06b_base.safetensors', 'url': 'https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/text_encoders/qwen_3_06b_base.safetensors', 'minBytes': 1000000000}, {'role': 'vae', 'kind': 'vae', 'subdirectory': 'vae', 'filename': 'qwen_image_vae.safetensors', 'url': 'https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/vae/qwen_image_vae.safetensors', 'minBytes': 200000000}], 'defaults': {'steps': 30, 'cfg': 4.0, 'sampler': 'er_sde', 'scheduler': 'simple', 'denoise': 1.0, 'sizes': [[1024, 1024], [832, 1216], [1216, 832]]}, 'promptPolicy': {'qualityPositive': 'very aesthetic, masterpiece, best quality', 'negativePreset': 'base', 'autoQuality': False, 'autoNegative': True}, 'capabilities': {'negativePrompt': True, 'modelOnlyLora': True}}, {'id': 'silvermoon', 'display': 'SilvermoonMix 2.9B', 'desc': '2.9B 系微调，手稳、多人强、不压画师 tag；28-50 步 / CFG 3-3.5', 'workflowId': 'anima-qwen-v1', 'deployable': False, 'accelerators': ['t4', 'tpu'], 'model': {'kind': 'unet', 'filename': '', 'aliases': ['silvermoon']}, 'artifacts': [{'role': 'textEncoder', 'kind': 'textEncoder', 'subdirectory': 'text_encoders', 'filename': 'qwen_3_06b_base.safetensors', 'url': 'https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/text_encoders/qwen_3_06b_base.safetensors', 'minBytes': 1000000000}, {'role': 'vae', 'kind': 'vae', 'subdirectory': 'vae', 'filename': 'qwen_image_vae.safetensors', 'url': 'https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/vae/qwen_image_vae.safetensors', 'minBytes': 200000000}], 'defaults': {'steps': 30, 'cfg': 3.5, 'sampler': 'euler', 'scheduler': 'simple', 'denoise': 1.0, 'sizes': [[1024, 1024], [832, 1216], [1216, 832]]}, 'promptPolicy': {'qualityPositive': 'masterpiece, best quality', 'negativePreset': 'base', 'autoQuality': True, 'autoNegative': True}, 'capabilities': {'negativePrompt': True, 'modelOnlyLora': True}}, {'id': '2.9b', 'display': 'Anima 2.9B', 'desc': '2.9B 扩层版（28 层扩到 40 层，截止 2026-07），28-50 步 / CFG 3-3.5；CFG 照搬 4.5 会过曝，官方例用 euler + sgm-uniform', 'workflowId': 'anima-qwen-v1', 'deployable': False, 'accelerators': ['t4', 'tpu'], 'model': {'kind': 'unet', 'filename': '', 'aliases': ['2.9b']}, 'artifacts': [{'role': 'textEncoder', 'kind': 'textEncoder', 'subdirectory': 'text_encoders', 'filename': 'qwen_3_06b_base.safetensors', 'url': 'https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/text_encoders/qwen_3_06b_base.safetensors', 'minBytes': 1000000000}, {'role': 'vae', 'kind': 'vae', 'subdirectory': 'vae', 'filename': 'qwen_image_vae.safetensors', 'url': 'https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/vae/qwen_image_vae.safetensors', 'minBytes': 200000000}], 'defaults': {'steps': 30, 'cfg': 3.5, 'sampler': 'euler', 'scheduler': 'simple', 'denoise': 1.0, 'sizes': [[1024, 1024], [832, 1216], [1216, 832]]}, 'promptPolicy': {'qualityPositive': 'masterpiece, best quality', 'negativePreset': 'base', 'autoQuality': True, 'autoNegative': True}, 'capabilities': {'negativePrompt': True, 'modelOnlyLora': True}}, {'id': 'moss-sft', 'display': 'MOSS-Image SFT', 'desc': '5B 文生图模型，擅长中英文文字渲染与自然语言构图；支持直接粘贴 JSON Layout，25 步 / CFG 2.5', 'workflowId': 'moss-image-v1', 'accelerators': ['t4'], 'model': {'kind': 'unet', 'filename': 'moss_image_sft_int8_convrot.safetensors', 'aliases': ['moss_image_sft']}, 'artifacts': [{'role': 'model', 'kind': 'unet', 'subdirectory': 'diffusion_models', 'filename': 'moss_image_sft_int8_convrot.safetensors', 'url': 'https://huggingface.co/Comfy-Org/MOSS-Image/resolve/2929efe3cdd506c0a430bcfca70a9a8d805cc095/diffusion_models/moss_image_sft_int8_convrot.safetensors', 'minBytes': 5413698958}, {'role': 'textEncoder', 'kind': 'textEncoder', 'subdirectory': 'text_encoders', 'filename': 'qwen3.5_9b_w4a8_gptq.safetensors', 'url': 'https://huggingface.co/Comfy-Org/MOSS-Image/resolve/2929efe3cdd506c0a430bcfca70a9a8d805cc095/text_encoders/qwen3.5_9b_w4a8_gptq.safetensors', 'minBytes': 7343591088}, {'role': 'vae', 'kind': 'vae', 'subdirectory': 'vae', 'filename': 'flux2-vae_small.safetensors', 'url': 'https://huggingface.co/Comfy-Org/MOSS-Image/resolve/2929efe3cdd506c0a430bcfca70a9a8d805cc095/vae/flux2-vae_small.safetensors', 'minBytes': 249521340}], 'defaults': {'steps': 25, 'cfg': 2.5, 'sampler': 'er_sde', 'scheduler': 'simple', 'denoise': 1.0, 'sizes': [[1024, 1024], [1216, 832], [832, 1216]]}, 'promptPolicy': {'qualityPositive': '', 'negativePreset': 'moss', 'autoQuality': False, 'autoNegative': True}, 'capabilities': {'negativePrompt': True, 'modelOnlyLora': False}}, {'id': 'generic', 'display': '通用 / 未知模型', 'desc': '按 Anima UNET + Qwen 兼容工作流尝试；未识别权重使用保守参数', 'workflowId': 'anima-qwen-v1', 'deployable': False, 'accelerators': ['t4', 'tpu'], 'model': {'kind': 'unet', 'filename': '', 'aliases': []}, 'artifacts': [{'role': 'textEncoder', 'kind': 'textEncoder', 'subdirectory': 'text_encoders', 'filename': 'qwen_3_06b_base.safetensors', 'url': 'https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/text_encoders/qwen_3_06b_base.safetensors', 'minBytes': 1000000000}, {'role': 'vae', 'kind': 'vae', 'subdirectory': 'vae', 'filename': 'qwen_image_vae.safetensors', 'url': 'https://huggingface.co/circlestone-labs/Anima/resolve/main/split_files/vae/qwen_image_vae.safetensors', 'minBytes': 200000000}], 'defaults': {'steps': 30, 'cfg': 4.5, 'sampler': 'er_sde', 'scheduler': 'simple', 'denoise': 1.0, 'sizes': [[1024, 1024]]}, 'promptPolicy': {'qualityPositive': '', 'negativePreset': 'generic', 'autoQuality': True, 'autoNegative': True}, 'capabilities': {'negativePrompt': True, 'modelOnlyLora': True}}], 'chatModels': [{'id': 'qwen3.8-27b', 'display': 'Qwen3.8-27B', 'desc': '独立中文多轮聊天；UD-Q3_K_XL 量化，适合免费 T4，4K 上下文', 'runtime': 'llama_cpp', 'recommended': True, 'accelerators': ['t4'], 'model': {'kind': 'gguf', 'filename': 'Qwen3.8-27B-UD-Q3_K_XL.gguf', 'aliases': []}, 'artifacts': [{'role': 'model', 'kind': 'gguf', 'root': 'content', 'subdirectory': 'models/llm', 'filename': 'Qwen3.8-27B-UD-Q3_K_XL.gguf', 'url': 'https://huggingface.co/unsloth/Qwen3.8-27B-GGUF/resolve/4af51b3542f775b0a8e4b310bfb3f17e01c306c9/Qwen3.8-27B-UD-Q3_K_XL.gguf', 'minBytes': 13146393504}], 'defaults': {'context': 4096, 'maxOutput': 1024, 'temperature': 1.0, 'topP': 0.95, 'topK': 20, 'minP': 0.0}}]}

REQUESTED_TARGET = os.environ.get("ANIMA_DEPLOY_TARGET", "image").strip().lower()
if REQUESTED_TARGET not in TARGETS:
    raise RuntimeError("ANIMA_DEPLOY_TARGET 只能是 image / chat，实际：%r" % REQUESTED_TARGET)
DEFAULT_MODEL_IDS = "[\"base\"]" if REQUESTED_TARGET == "image" else "[\"qwen3.8-27b\"]"
REQUESTED_MODEL_IDS = json.loads(os.environ.get("ANIMA_MODEL_IDS", DEFAULT_MODEL_IDS))

# =============================================================================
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

if REQUESTED_TARGET == "image":
    exec('# =============================================================================\n# 步骤 2/4-A：ComfyUI 本体 + Python 依赖（幂等：已存在则跳过）\n# =============================================================================\nprint("=" * 70)\nprint("步骤 2/4-A：安装 ComfyUI（git clone + pip 依赖）")\nprint("=" * 70)\n\n\ndef _comfy_version():\n    try:\n        text = (COMFY / "comfyui_version.py").read_text(encoding="utf-8", errors="replace")\n    except OSError:\n        return ""\n    match = re.search(r\'__version__\\s*=\\s*"([^"]+)"\', text)\n    return match.group(1) if match else ""\n\n\nCOMFY_REF_MARKER = COMFY / ".anima_comfy_ref"\n\n\ndef _checkout_comfy_ref():\n    wanted = COMFY_REF.lstrip("v")\n    current = _comfy_version()\n    marker = ""\n    try:\n        marker = COMFY_REF_MARKER.read_text(encoding="utf-8").strip()\n    except OSError:\n        pass\n    if current == wanted and marker == COMFY_REF:\n        log("ComfyUI 已固定在验证版本 %s" % COMFY_REF)\n        return\n    log("固定使用 ComfyUI %s（当前 %s），切换中…" % (COMFY_REF, current or "未知"))\n    run(["git", "-C", str(COMFY), "fetch", "--depth", "1",\n         "origin", "tag", COMFY_REF], timeout=300)\n    run(["git", "-C", str(COMFY), "checkout", "-f", COMFY_REF], timeout=120)\n    COMFY_REF_MARKER.write_text(COMFY_REF, encoding="utf-8")\n    log("ComfyUI 已切换到 %s" % COMFY_REF)\n\n\nif (COMFY / "main.py").exists():\n    log("ComfyUI 已存在，跳过 git clone: %s" % COMFY)\n    _checkout_comfy_ref()\nelse:\n    if COMFY.exists():\n        shutil.rmtree(COMFY, ignore_errors=True)\n    last_error = None\n    for attempt in range(1, 4):\n        try:\n            command = ["git", "clone", "--depth", "1", "--branch", COMFY_REF,\n                       "https://github.com/comfyanonymous/ComfyUI.git", str(COMFY)]\n            run(command, timeout=600)\n            last_error = None\n            break\n        except Exception as exc:\n            last_error = exc\n            log("git clone 第 %d/3 次失败: %r" % (attempt, exc))\n            shutil.rmtree(COMFY, ignore_errors=True)\n            time.sleep(5 * attempt)\n    if last_error is not None:\n        raise RuntimeError(\n            "git clone 连续 3 次失败（Colab 访问 GitHub 异常）。稍后重跑本 cell 即可：%r"\n            % (last_error,)\n        )\n    COMFY_REF_MARKER.write_text(COMFY_REF, encoding="utf-8")\n    log("ComfyUI 克隆完成")\n\n\ndef _write_tpu_requirements():\n    """TPU 镜像自带配对的 torch/torch_tpu，装 requirements 时必须跳过 torch 三件套。"""\n    kept = []\n    for line in (COMFY / "requirements.txt").read_text(encoding="utf-8").splitlines():\n        stripped = line.strip()\n        if not stripped or stripped.startswith("#"):\n            kept.append(line)\n            continue\n        pkg = re.split(r"[=<>!~\\[ ;]", stripped)[0].lower()\n        if pkg in ("torch", "torchvision", "torchaudio"):\n            continue\n        kept.append(line)\n    path = CONTENT / "requirements_tpu.txt"\n    path.write_text("\\n".join(kept) + "\\n", encoding="utf-8")\n    return path\n\n\ndeps_marker = COMFY / (".anima_deps_ok_tpu" if ACCELERATOR == "tpu" else ".anima_deps_ok")\nmarker_value = ""\nif deps_marker.exists():\n    marker_value = deps_marker.read_text(encoding="utf-8", errors="replace").strip()\ndeps_ready = deps_marker.exists() and marker_value == COMFY_REF\nif deps_ready:\n    log("Python 依赖已装过，跳过 pip install")\nelse:\n    if ACCELERATOR == "tpu":\n        log("安装 ComfyUI 依赖（TPU：跳过 torch/torchvision/torchaudio，保留镜像配对版本）...")\n        requirements = _write_tpu_requirements()\n    else:\n        log("安装 ComfyUI 依赖（1-3 分钟，镜像自带 torch 不会重装）...")\n        requirements = COMFY / "requirements.txt"\n    run(\n        [sys.executable, "-m", "pip", "install", "-q", "--no-input",\n         "-r", str(requirements)],\n        timeout=1200,\n    )\n    deps_marker.write_text(COMFY_REF, encoding="utf-8")\n    log("依赖安装完成")\n\ntry:\n    import aiohttp\n    log("aiohttp 可用: %s" % aiohttp.__version__)\nexcept Exception:\n    log("aiohttp 缺失，安装中 ...")\n    run([sys.executable, "-m", "pip", "install", "-q", "--no-input", "aiohttp"], timeout=300)\n    import aiohttp\n    log("aiohttp 已安装: %s" % aiohttp.__version__)\n', globals())

# =============================================================================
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

if REQUESTED_TARGET == "image":
    exec('# =============================================================================\n# 步骤 2/4-C：启动 ComfyUI（T4: --force-fp16 / TPU: 打设备补丁 + --bf16-unet）\n# =============================================================================\nprint("=" * 70)\nprint("步骤 2/4-C：启动 ComfyUI（%s）"\n      % ("TPU bf16" if ACCELERATOR == "tpu" else "T4 fp16"))\nprint("=" * 70)\n\nTPU_HELPER = """def is_tpu():\n    return torch.accelerator.is_available() and torch.accelerator.current_accelerator().type == "tpu"\n\n"""\n\nTPU_PATCHES = [\n    # 设备选择\n    ("""def get_torch_device():\n    global cpu_state""",\n     TPU_HELPER + """def get_torch_device():\n    global cpu_state"""),\n    ("""        if is_intel_xpu():\n            return torch.device("xpu", torch.xpu.current_device())""",\n     """        if is_tpu():\n            return torch.device("tpu")\n        elif is_intel_xpu():\n            return torch.device("xpu", torch.xpu.current_device())"""),\n    ("""        elif is_intel_xpu():\n            for i in range(torch.xpu.device_count()):\n                devices.append(torch.device("xpu", i))""",\n     """        elif is_tpu():\n            for i in range(torch.accelerator.device_count()):\n                devices.append(torch.device("tpu", i))\n        elif is_intel_xpu():\n            for i in range(torch.xpu.device_count()):\n                devices.append(torch.device("xpu", i))"""),\n    # 显存统计\n    ("""        if is_intel_xpu():\n            stats = torch.xpu.memory_stats(dev)\n            mem_reserved = stats[\'reserved_bytes.all.current\']\n            mem_total_xpu = torch.xpu.get_device_properties(dev).total_memory""",\n     """        if is_tpu():\n            mem_total_torch = torch.accelerator.memory_reserved()\n            _, mem_total = torch.accelerator.get_memory_info(dev)\n        elif is_intel_xpu():\n            stats = torch.xpu.memory_stats(dev)\n            mem_reserved = stats[\'reserved_bytes.all.current\']\n            mem_total_xpu = torch.xpu.get_device_properties(dev).total_memory"""),\n    ("""        if is_intel_xpu():\n            stats = torch.xpu.memory_stats(dev)\n            mem_active = stats[\'active_bytes.all.current\']""",\n     """        if is_tpu():\n            mem_active = torch.accelerator.memory_allocated()\n            mem_reserved = torch.accelerator.memory_reserved()\n            mem_free_tpu, _ = torch.accelerator.get_memory_info(dev)\n            mem_free_torch = mem_reserved - mem_active\n            mem_free_total = mem_free_tpu + mem_free_torch\n        elif is_intel_xpu():\n            stats = torch.xpu.memory_stats(dev)\n            mem_active = stats[\'active_bytes.all.current\']"""),\n    # 设备名与切换（torch.tpu.* 是内部接口，用户代码直接调会抛错）\n    ("""        elif device.type == "xpu":\n            return "{} {}".format(device, torch.xpu.get_device_name(device))""",\n     """        elif device.type == "tpu":\n            return "{}".format(device.type)\n        elif device.type == "xpu":\n            return "{} {}".format(device, torch.xpu.get_device_name(device))"""),\n    ("""    if is_device_cuda(device):\n        torch.cuda.set_device(device)\n    elif is_device_xpu(device):\n        torch.xpu.set_device(device)""",\n     """    if is_tpu():\n        torch.accelerator.set_device_index(device)\n    elif is_device_cuda(device):\n        torch.cuda.set_device(device)\n    elif is_device_xpu(device):\n        torch.xpu.set_device(device)"""),\n    # 精度策略：TPU 只吃 bf16\n    ("""def should_use_fp16(device=None, model_params=0, prioritize_performance=True, manual_cast=False):\n    if device is not None:\n        if is_device_cpu(device):\n            return False\n""",\n     """def should_use_fp16(device=None, model_params=0, prioritize_performance=True, manual_cast=False):\n    if device is not None:\n        if is_device_cpu(device):\n            return False\n\n    if is_tpu():\n        return False\n"""),\n    ("""    if is_intel_xpu():\n        return torch.xpu.is_bf16_supported()""",\n     """    if is_tpu():\n        return True\n\n    if is_intel_xpu():\n        return torch.xpu.is_bf16_supported()"""),\n    # 同步与缓存\n    ("""def synchronize():\n    if cpu_mode():\n        return\n    if is_intel_xpu():""",\n     """def synchronize():\n    if cpu_mode():\n        return\n    if is_tpu():\n        torch.accelerator.synchronize()\n    elif is_intel_xpu():"""),\n    ("""    if cpu_state == CPUState.MPS:\n        torch.mps.empty_cache()\n    elif is_intel_xpu():""",\n     """    if cpu_state == CPUState.MPS:\n        torch.mps.empty_cache()\n    elif is_tpu():\n        torch.accelerator.empty_cache()\n    elif is_intel_xpu():"""),\n]\n\n\ndef patch_model_management_tpu():\n    path = COMFY / "comfy" / "model_management.py"\n    source = path.read_text(encoding="utf-8")\n    if "def is_tpu(" in source:\n        log("TPU 设备补丁已存在，跳过")\n        return\n    patched = source\n    for index, (old, new) in enumerate(TPU_PATCHES, 1):\n        if old not in patched:\n            raise RuntimeError(\n                "TPU 设备补丁第 %d/%d 处锚点缺失：ComfyUI %s 与补丁不匹配。"\n                "TPU 模式固定使用 %s；请删除 /content/ComfyUI 后重跑，"\n                "或「运行时 → 断开并删除运行时」再 Run all。"\n                % (index, len(TPU_PATCHES), _comfy_version() or "未知", COMFY_TPU_TAG)\n            )\n        patched = patched.replace(old, new, 1)\n    path.write_text(patched, encoding="utf-8")\n    # 只编译、不 import：kernel import torch 会占住 TPU。\n    run([sys.executable, "-m", "py_compile", str(path)], timeout=60)\n    shutil.rmtree(COMFY / "comfy" / "__pycache__", ignore_errors=True)\n    log("已给 comfy/model_management.py 打上 %d 处 TPU 设备补丁"\n        % len(TPU_PATCHES))\n\n\ndef comfy_ready():\n    return http_status(COMFY_URL + "/object_info", timeout=3.0) == 200\n\n\ndef comfy_device_name():\n    try:\n        stats = http_json(COMFY_URL + "/system_stats", timeout=10)\n        devices = stats.get("devices") or []\n        if devices and isinstance(devices[0], dict):\n            return str(devices[0].get("name") or "")\n    except Exception:\n        pass\n    return ""\n\n\ndef comfy_mismatch():\n    current = comfy_device_name().lower()\n    if ACCELERATOR == "tpu":\n        return "tpu" not in current\n    return "tpu" in current\n\n\nkill_matching("llama-server")\nif comfy_ready() and not comfy_mismatch():\n    log("ComfyUI 已在运行，跳过启动")\nelse:\n    if comfy_ready():\n        log("现有 ComfyUI 设备与本次 %s 不匹配，重启服务…" % DEVICE_LABEL)\n    kill_matching("main.py --listen")\n    if ACCELERATOR == "tpu":\n        patch_model_management_tpu()\n    flags = ["--bf16-unet"] if ACCELERATOR == "tpu" else ["--force-fp16"]\n    log("后台启动 ComfyUI（%s，日志 %s）..."\n        % ("bf16" if ACCELERATOR == "tpu" else "fp16", COMFY_LOG))\n    log_handle = open(COMFY_LOG, "ab")\n    subprocess.Popen(\n        [sys.executable, "main.py", "--listen", "127.0.0.1", "--port", "8188"] + flags,\n        cwd=str(COMFY),\n        stdout=log_handle,\n        stderr=subprocess.STDOUT,\n        start_new_session=True,\n    )\n    timeout = 360 if ACCELERATOR == "tpu" else 240\n    if not wait_until("ComfyUI 就绪（/object_info 返回 200）", comfy_ready, timeout=timeout):\n        log_text = tail(COMFY_LOG, 60)\n        print(log_text)\n        if ACCELERATOR == "tpu" and "TPU is already in use" in log_text:\n            raise RuntimeError(\n                "TPU 被其它进程占用（见上方日志）。请「运行时 → 断开并删除运行时」后重新 Run all。"\n            )\n        raise RuntimeError(\n            "ComfyUI 启动超时（见上方日志）。常见原因：模型缺失 / 显存不足 / 端口占用。"\n            "修复后重跑本 cell。"\n        )\n    log("ComfyUI 已就绪: " + COMFY_URL)\n\ntry:\n    stats = http_json(COMFY_URL + "/system_stats", timeout=15)\n    system = stats.get("system", {})\n    log("ComfyUI %s / python %s / torch %s"\n        % (system.get("comfyui_version", "?"),\n           system.get("python_version", "?"),\n           system.get("pytorch_version", "?")))\n    devices = stats.get("devices") or []\n    if devices and isinstance(devices[0], dict):\n        log("ComfyUI 计算设备: %s" % devices[0].get("name"))\nexcept Exception as exc:\n    log("读取 /system_stats 失败（不影响出图）: %r" % (exc,))\n\nif "moss-sft" in REQUESTED_MODEL_IDS:\n    object_info = http_json(COMFY_URL + "/object_info", timeout=30)\n    required_nodes = {"CLIPLoader", "UNETLoader", "VAELoader", "EmptyFlux2LatentImage",\n                      "SkipLayerGuidanceDiTSimple", "KSampler"}\n    missing_nodes = sorted(required_nodes - set(object_info))\n    if missing_nodes:\n        raise RuntimeError(\n            "当前 ComfyUI 缺少 MOSS 原生节点：%s。请重新部署到验证版本 %s。"\n            % (", ".join(missing_nodes), COMFY_REF)\n        )\n    log("MOSS 原生节点检查通过")\nwrite_runtime_state("ready")\n', globals())

if REQUESTED_TARGET == "chat":
    exec('# =============================================================================\n# 聊天模式：编译 llama.cpp + 启动 Qwen3.8（T4 CUDA，按需切换）\n# =============================================================================\nLLAMA_TAG_MARKER = CONTENT / ".anima_llama_cpp_tag"\n\n\ndef install_llama_cpp():\n    installed_tag = ""\n    if LLAMA_TAG_MARKER.exists():\n        installed_tag = LLAMA_TAG_MARKER.read_text(encoding="utf-8").strip()\n    if LLAMA_SERVER.exists() and installed_tag == LLAMA_CPP_TAG:\n        log("llama.cpp 已就绪: %s" % LLAMA_CPP_TAG)\n        return\n    if not (LLAMA / ".git").exists():\n        if LLAMA.exists():\n            shutil.rmtree(LLAMA, ignore_errors=True)\n        run(["git", "clone", "--depth", "1", "--branch", LLAMA_CPP_TAG,\n             "https://github.com/ggml-org/llama.cpp.git", str(LLAMA)], timeout=600)\n    else:\n        run(["git", "-C", str(LLAMA), "fetch", "--depth", "1",\n             "origin", "tag", LLAMA_CPP_TAG], timeout=300)\n    run(["git", "-C", str(LLAMA), "checkout", "-f", LLAMA_CPP_TAG], timeout=120)\n    log("编译 llama.cpp %s（T4 / sm_75，首次约需数分钟）..." % LLAMA_CPP_TAG)\n    run([\n        "cmake", "-S", str(LLAMA), "-B", str(LLAMA / "build"),\n        "-DGGML_CUDA=ON", "-DCMAKE_CUDA_ARCHITECTURES=75",\n        "-DCMAKE_BUILD_TYPE=Release", "-DLLAMA_BUILD_TESTS=OFF",\n        "-DLLAMA_BUILD_EXAMPLES=OFF",\n    ], timeout=600)\n    run(["cmake", "--build", str(LLAMA / "build"), "--config", "Release",\n         "--target", "llama-server", "-j2"], timeout=1800)\n    if not LLAMA_SERVER.exists():\n        raise RuntimeError("llama.cpp 编译结束但未找到 llama-server，请查看上方构建日志")\n    LLAMA_TAG_MARKER.write_text(LLAMA_CPP_TAG, encoding="utf-8")\n    log("llama.cpp 编译完成")\n\n\ndef llama_ready():\n    return http_status(LLAMA_URL + "/health", timeout=3.0) == 200\n\n\ndef start_llama_with_fallback(model_path, defaults):\n    free_gb = free_vram_gb()\n    if free_gb >= 13.0:\n        candidates = [999, 48, 32, 24, 16]\n    elif free_gb >= 9.0:\n        candidates = [48, 32, 24, 16, 8]\n    else:\n        candidates = [32, 24, 16, 8, 0]\n    log("当前空闲显存约 %.1f GB；GPU 分层候选: %s" % (free_gb, candidates))\n    last_log = ""\n    for layers in candidates:\n        kill_matching("llama-server")\n        command = [\n            str(LLAMA_SERVER),\n            "--model", str(model_path),\n            "--alias", "qwen3.8-27b",\n            "--host", "127.0.0.1", "--port", "8000",\n            "--n-gpu-layers", str(layers),\n            "--ctx-size", str(defaults["context"]),\n            "--parallel", "1",\n            "--cache-type-k", "q8_0", "--cache-type-v", "q8_0",\n            "--flash-attn", "on", "--jinja",\n            "--temp", str(defaults["temperature"]),\n            "--top-p", str(defaults["topP"]),\n            "--top-k", str(defaults["topK"]),\n            "--min-p", str(defaults["minP"]),\n        ]\n        log("启动 Qwen3.8（GPU layers=%s，日志 %s）" % (layers, LLAMA_LOG))\n        with open(LLAMA_LOG, "ab") as log_handle:\n            proc = subprocess.Popen(\n                command, stdout=log_handle, stderr=subprocess.STDOUT,\n                start_new_session=True,\n            )\n        deadline = time.time() + 600\n        while time.time() < deadline:\n            if llama_ready():\n                log("Qwen3.8 聊天服务已就绪: %s" % LLAMA_URL)\n                write_runtime_state("ready")\n                return\n            if proc.poll() is not None:\n                last_log = tail(LLAMA_LOG, 50)\n                lower = last_log.lower()\n                if any(marker in lower for marker in (\n                    "out of memory", "failed to allocate", "cudamalloc", "cuda error",\n                )):\n                    log("GPU layers=%s 显存不足，减少分层后重试" % layers)\n                    break\n                print(last_log)\n                raise RuntimeError("llama-server 启动失败（见上方日志）")\n            time.sleep(3)\n        else:\n            kill_matching("llama-server")\n            print(tail(LLAMA_LOG, 50))\n            raise RuntimeError("Qwen3.8 启动超时；模型可能仍在加载，请查看 llama.log 后重试")\n    print(last_log)\n    raise RuntimeError("所有 GPU 分层档位均未启动成功；请重启会话释放显存后重试")\n\n\nkill_matching("main.py --listen")\ntry:\n    import aiohttp\nexcept ImportError:\n    run([sys.executable, "-m", "pip", "install", "-q", "--no-input", "aiohttp"], timeout=300)\ninstall_llama_cpp()\nchat_profile = model_by_id(MODEL_CATALOG, REQUESTED_MODEL_IDS[0], "chat")\nchat_artifact = next(item for item in chat_profile["artifacts"] if item["role"] == "model")\nstart_llama_with_fallback(artifact_destination(chat_artifact), chat_profile["defaults"])\n', globals())

# =============================================================================
# 步骤 3/4：写入网关并启动（随机 token 鉴权，只暴露 App 需要的接口）
# =============================================================================
print("=" * 70)
print("步骤 3/4：启动 token 鉴权网关（127.0.0.1:8081）")
print("=" * 70)

GATEWAY_SRC = r'''
#!/usr/bin/env python3
"""Anima Gateway: token-auth reverse proxy for ComfyUI and llama.cpp.

Exposes only the endpoints the Android App needs, on 127.0.0.1:8081.
Public traffic arrives through a Cloudflare quick tunnel:

    App --HTTPS/WSS--> cloudflared --HTTP/WS--> gateway:8081 --> ComfyUI:8188
                                                           --> llama.cpp:8000

Run:  python gateway.py --token <random> [--port 8081] [--comfy http://127.0.0.1:8188]

Dependencies: python stdlib + aiohttp (installed by the notebook if missing).
The token is never written to logs.
"""
import argparse
import asyncio
import hmac
import json
import os
import re
import subprocess
import sys
import urllib.parse

try:
    from aiohttp import ClientError, ClientSession, ClientTimeout, WSMsgType, web
except ImportError:  # pragma: no cover - the notebook installs it first
    sys.stderr.write("aiohttp is required: python -m pip install aiohttp\n")
    raise

GATEWAY_VERSION = "0.2.0"
COMFY = os.environ.get("COMFY_URL", "http://127.0.0.1:8188").rstrip("/")
COMFY_ROOT = os.environ.get("COMFY_ROOT", "/content/ComfyUI")
LLAMA = os.environ.get("LLAMA_URL", "http://127.0.0.1:8000").rstrip("/")
RUNTIME_STATE = os.environ.get("ANIMA_RUNTIME_STATE", "/content/anima_runtime.json")
TOKEN = ""
HEALTH_PATH = "/anima/v1/health"

# name -> model sub directory, used to report accurate file sizes
SIZE_DIRS = {
    "diffusion_models": "diffusion_models",
    "checkpoints": "checkpoints",
    "text_encoders": "text_encoders",
    "vae": "vae",
    "loras": "loras",
}

# 部署脚本会传入实际加速卡；TPU 的 ComfyUI /system_stats 只报 "tpu"，
# 用 DEVICE_LABEL 把它变成 App 里更好读的 "TPU v5e1"。
ACCELERATOR = os.environ.get("ANIMA_ACCELERATOR", "").strip().lower()
DEVICE_LABEL = os.environ.get("ANIMA_DEVICE_LABEL", "").strip()
_device_cache = {"name": DEVICE_LABEL or "unknown", "vram_total_gb": 0.0}


def _err(status, error):
    return web.json_response({"ok": False, "error": error}, status=status)


def _authed(request):
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return False
    return hmac.compare_digest(header[7:].strip(), TOKEN)


async def _fetch_json(session, path, timeout=10.0):
    async with session.get(COMFY + path, timeout=ClientTimeout(total=timeout)) as resp:
        body = await resp.read()
        if resp.status != 200:
            raise _UpstreamError(resp.status, body)
        return json.loads(body.decode("utf-8"))


class _UpstreamError(Exception):
    def __init__(self, status, body=b""):
        self.status = status
        self.body = body


def _probe_device():
    """Best-effort GPU name/VRAM via nvidia-smi, cached at startup."""
    if ACCELERATOR == "tpu":
        return
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        first = out.stdout.decode("utf-8", "replace").strip().splitlines()[0]
        name, mem_mb = [part.strip() for part in first.split(",")[:2]]
        _device_cache["name"] = name
        _device_cache["vram_total_gb"] = round(float(mem_mb) / 1024.0, 1)
    except Exception:
        pass


def _clean_device_name(raw):
    """ComfyUI may report e.g. "cuda:0 Tesla T4 : cudaMallocAsync"."""
    name = re.sub(r"^cuda:\d+\s+", "", str(raw or "")).strip()
    name = re.sub(r"\s*:\s*cudaMallocAsync.*$", "", name, flags=re.IGNORECASE).strip()
    return name


def _size_gb(sub, name):
    path = os.path.join(COMFY_ROOT, "models", SIZE_DIRS.get(sub, sub), name)
    try:
        return round(os.path.getsize(path) / 1024 ** 3, 1)
    except OSError:
        return None


def _first_choice(info, node, field):
    """Pull the allowed-value list for one input from a /object_info payload."""
    try:
        node_info = info[node]
        spec = node_info["input"]
        val = None
        for group in ("required", "optional"):
            if field in spec.get(group, {}):
                val = spec[group][field]
                break
        if not val:
            return []
        choices = val[0]
        if isinstance(choices, list):
            return [str(c) for c in choices]
    except (KeyError, IndexError, TypeError):
        pass
    return []


def _collect(info, nodes, field):
    out = []
    for node in nodes:
        for name in _first_choice(info, node, field):
            if name not in out:
                out.append(name)
    return out


def _comfy_error(resp):
    """Translate an upstream ComfyUI error into the contract error shape."""
    try:
        return web.json_response(
            {"ok": False, "error": "comfy_error", "status": resp.status},
            status=502 if resp.status >= 500 else resp.status,
        )
    except Exception:
        return _err(502, "comfy_unreachable")


def _history_params(prompt_nodes, extra_data=None):
    """Extract generation params by node types and links, with optional App metadata."""
    params = {
        "model": "",
        "profileId": "",
        "workflowId": "",
        "artifact": "",
        "textEncoder": "",
        "vae": "",
        "lora": None,
        "loraStrength": 1.0,
        "positive": "",
        "negative": "",
        "seed": None,
        "steps": None,
        "cfg": None,
        "sampler": "",
        "scheduler": "",
        "width": None,
        "height": None,
        "batch": None,
    }
    if isinstance(prompt_nodes, dict):
        nodes = {
            str(node_id): node for node_id, node in prompt_nodes.items()
            if isinstance(node, dict) and isinstance(node.get("inputs"), dict)
        }

        def linked_node(reference):
            if isinstance(reference, (list, tuple)) and reference:
                return nodes.get(str(reference[0]))
            return None

        def first_node(class_types):
            return next((node for node in nodes.values()
                         if node.get("class_type") in class_types), None)

        sampler_node = first_node(("KSampler", "KSamplerAdvanced"))
        ks = sampler_node.get("inputs", {}) if sampler_node else {}
        params["seed"] = ks.get("seed")
        params["steps"] = ks.get("steps")
        params["cfg"] = ks.get("cfg")
        params["sampler"] = ks.get("sampler_name", "") or ""
        params["scheduler"] = ks.get("scheduler", "") or ""

        for key, target in (("positive", "positive"), ("negative", "negative")):
            encoder = linked_node(ks.get(key))
            if encoder is None or encoder.get("class_type") != "CLIPTextEncode":
                encoder = first_node(("CLIPTextEncode",))
                if target == "negative" and encoder is not None:
                    encoders = [node for node in nodes.values()
                                if node.get("class_type") == "CLIPTextEncode"]
                    if len(encoders) > 1:
                        encoder = encoders[1]
            if encoder:
                params[target] = encoder.get("inputs", {}).get("text", "") or ""

        latent_node = linked_node(ks.get("latent_image"))
        if latent_node is None:
            latent_node = first_node(("EmptyLatentImage", "EmptySD3LatentImage", "EmptyFlux2LatentImage"))
        latent = latent_node.get("inputs", {}) if latent_node else {}
        params["width"] = latent.get("width")
        params["height"] = latent.get("height")
        params["batch"] = latent.get("batch_size", latent.get("batch"))

        seen = set()
        model_ref = ks.get("model")
        while model_ref is not None:
            model_node = linked_node(model_ref)
            if model_node is None:
                break
            node_id = str(model_ref[0])
            if node_id in seen:
                break
            seen.add(node_id)
            inputs = model_node.get("inputs", {})
            class_type = model_node.get("class_type")
            if class_type in ("LoraLoaderModelOnly", "LoraLoader"):
                if params["lora"] is None:
                    params["lora"] = inputs.get("lora_name") or None
                    params["loraStrength"] = inputs.get("strength_model", 1.0)
                model_ref = inputs.get("model")
                continue
            if class_type in ("SkipLayerGuidanceDiTSimple", "SkipLayerGuidanceDiT",
                              "ModelSamplingAuraFlow", "ModelSamplingFlux"):
                model_ref = inputs.get("model")
                continue
            if class_type == "UNETLoader":
                params["model"] = inputs.get("unet_name", "") or ""
            elif class_type in ("CheckpointLoaderSimple", "CheckpointLoader"):
                params["model"] = inputs.get("ckpt_name", "") or ""
            break

        positive_node = linked_node(ks.get("positive"))
        clip_node = linked_node(positive_node.get("inputs", {}).get("clip")) if positive_node else None
        if clip_node is None:
            clip_node = first_node(("CLIPLoader",))
        if clip_node:
            clip_inputs = clip_node.get("inputs", {})
            params["textEncoder"] = clip_inputs.get("clip_name", clip_inputs.get("clip_name1", "")) or ""

        decoder = first_node(("VAEDecode",))
        vae_node = linked_node(decoder.get("inputs", {}).get("vae")) if decoder else None
        if vae_node is None:
            vae_node = first_node(("VAELoader",))
        if vae_node:
            params["vae"] = vae_node.get("inputs", {}).get("vae_name", "") or ""

    metadata = extra_data.get("anima") if isinstance(extra_data, dict) else None
    if isinstance(metadata, dict):
        for key in ("profileId", "workflowId", "artifact", "textEncoder", "vae", "loraStrength"):
            if key in metadata and metadata[key] is not None:
                params[key] = metadata[key]
        if "lora" in metadata:
            params["lora"] = metadata.get("lora") or None
        if metadata.get("artifact"):
            params["model"] = metadata["artifact"]
    return params


def _history_item(prompt_id, record):
    """Convert one ComfyUI /history record into a contract §4 item (or None)."""
    if not isinstance(record, dict):
        return None
    outputs = record.get("outputs") or {}
    images = []
    for node_out in outputs.values():
        if not isinstance(node_out, dict):
            continue
        for image in node_out.get("images") or []:
            if not isinstance(image, dict) or not image.get("filename"):
                continue
            if image.get("type", "output") != "output":
                continue
            images.append(
                {
                    "filename": image.get("filename", ""),
                    "subfolder": image.get("subfolder", ""),
                    "type": image.get("type", "output"),
                    "node": image.get("node"),
                }
            )
    if not images:
        return None

    prompt_nodes = {}
    extra_data = {}
    prompt_meta = record.get("prompt")
    if isinstance(prompt_meta, list) and len(prompt_meta) >= 3:
        if isinstance(prompt_meta[2], dict):
            prompt_nodes = prompt_meta[2]
        if len(prompt_meta) >= 4 and isinstance(prompt_meta[3], dict):
            extra_data = prompt_meta[3]

    created = 0
    status = record.get("status") or {}
    messages = status.get("messages") or []
    for message in messages:
        if not isinstance(message, (list, tuple)) or len(message) < 2:
            continue
        if message[0] in ("execution_start", "execution_success", "execution_error"):
            data = message[1] if isinstance(message[1], dict) else {}
            stamp = data.get("timestamp")
            if isinstance(stamp, (int, float)) and stamp > 0:
                created = max(created, int(stamp / 1000) if stamp > 1e12 else int(stamp))
                break

    status_str = status.get("status_str") or ""
    if status.get("completed") or status_str == "success":
        state = "success"
    else:
        state = status_str or "unknown"

    return {
        "prompt_id": prompt_id,
        "status": state,
        "images": images,
        "created": created,
        "params": _history_params(prompt_nodes, extra_data),
    }


async def _probe_system_stats(session):
    try:
        return await _fetch_json(session, "/system_stats", timeout=3.0)
    except Exception:
        return None


def _runtime_state():
    try:
        with open(RUNTIME_STATE, "r", encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


async def _probe_chat(session):
    try:
        async with session.get(LLAMA + "/health", timeout=ClientTimeout(total=3.0)) as response:
            if response.status != 200:
                return False
            payload = await response.json(content_type=None)
            return payload.get("status") in ("ok", "ready") or payload.get("ok") is True
    except (ClientError, asyncio.TimeoutError, OSError, ValueError):
        return False


# ---------------------------------------------------------------- auth


@web.middleware
async def auth_middleware(request, handler):
    if request.path == HEALTH_PATH:
        return await handler(request)
    if not _authed(request):
        response = _err(401, "unauthorized")
        response.headers["Connection"] = "close"
        return response
    return await handler(request)


# ---------------------------------------------------------------- endpoints


async def handle_health(request):
    session = request.app["session"]
    authed = _authed(request)
    state = _runtime_state()
    ready_target = state.get("target") if state.get("status") == "ready" else ""
    payload = {
        "ok": True,
        "comfy": False,
        "chat": False,
        "mode": ready_target or "switching",
        "target": state.get("target") or "",
        "status": state.get("status") or "",
        "gateway": GATEWAY_VERSION,
        "queue": {"running": 0, "pending": 0},
        "device": _device_cache["name"],
        "vram_total_gb": _device_cache["vram_total_gb"],
    }
    stats, chat_ready = await asyncio.gather(
        _probe_system_stats(session), _probe_chat(session)
    )
    payload["chat"] = chat_ready
    if stats is not None:
        payload["comfy"] = True
        if not state:
            payload.update({"mode": "image", "target": "image", "status": "ready"})
        devices = stats.get("devices") or []
        if devices and isinstance(devices[0], dict):
            cleaned = _clean_device_name(devices[0].get("name"))
            if cleaned:
                if cleaned.lower() == "tpu" and DEVICE_LABEL:
                    cleaned = DEVICE_LABEL
                payload["device"] = cleaned
                _device_cache["name"] = cleaned
            vram = devices[0].get("vram_total")
            if isinstance(vram, (int, float)) and vram > 0:
                payload["vram_total_gb"] = round(vram / 1024 ** 3, 1)
                _device_cache["vram_total_gb"] = payload["vram_total_gb"]
        if authed:
            try:
                queue = await _fetch_json(session, "/queue", timeout=3.0)
                running = [item[1] for item in queue.get("queue_running") or [] if len(item) > 1]
                pending = [item[1] for item in queue.get("queue_pending") or [] if len(item) > 1]
                payload["queue"] = {"running": running, "pending": pending}
            except Exception:
                pass
    elif chat_ready and not state:
        payload.update({"mode": "chat", "target": "chat", "status": "ready"})
    return web.json_response(payload)


async def handle_info(request):
    session = request.app["session"]
    try:
        info = await _fetch_json(session, "/object_info", timeout=20.0)
    except _UpstreamError:
        return _err(502, "comfy_unreachable")
    except Exception:
        return _err(502, "comfy_unreachable")

    unets = _collect(info, ["UNETLoader"], "unet_name")
    checkpoints = _collect(info, ["CheckpointLoaderSimple", "CheckpointLoader"], "ckpt_name")
    loras = _collect(info, ["LoraLoaderModelOnly", "LoraLoader"], "lora_name")
    vaes = _collect(info, ["VAELoader"], "vae_name")
    text_encoders = _collect(info, ["CLIPLoader"], "clip_name")
    samplers = _collect(info, ["KSampler", "KSamplerAdvanced"], "sampler_name")
    schedulers = _collect(info, ["KSampler", "KSamplerAdvanced"], "scheduler")

    def pick(candidates, available):
        for name in candidates:
            if name in available:
                return name
        return available[0] if available else ""

    defaults = {
        "unet": pick(
            ["anima-base-v1.0.safetensors", "anima-aesthetic-v1.1.safetensors"], unets
        ),
        "vae": pick(["qwen_image_vae.safetensors"], vaes),
        "text_encoder": pick(["qwen_3_06b_base.safetensors"], text_encoders),
    }
    return web.json_response(
        {
            "ok": True,
            "unets": [{"name": n, "size_gb": _size_gb("diffusion_models", n)} for n in unets],
            "checkpoints": [{"name": n, "size_gb": _size_gb("checkpoints", n)} for n in checkpoints],
            "loras": [{"name": n, "size_gb": _size_gb("loras", n)} for n in loras],
            "vaes": [{"name": n} for n in vaes],
            "text_encoders": [{"name": n} for n in text_encoders],
            "samplers": samplers,
            "schedulers": schedulers,
            "defaults": defaults,
            "device": _device_cache["name"],
            "vram_total_gb": _device_cache["vram_total_gb"],
        }
    )


async def _forward_json(request, path, method="GET"):
    session = request.app["session"]
    try:
        kwargs = {}
        if method == "POST":
            raw = await request.read()
            kwargs["data"] = raw
            kwargs["headers"] = {"Content-Type": request.content_type or "application/json"}
        async with session.request(
            method,
            COMFY + path,
            timeout=ClientTimeout(total=30.0),
            **kwargs,
        ) as resp:
            body = await resp.read()
            # ComfyUI sends "application/json; charset=utf-8" -- pass it as a
            # raw header, aiohttp rejects charset in the content_type argument.
            headers = {
                "Content-Type": resp.headers.get("Content-Type", "application/json"),
                "Cache-Control": "no-store",
            }
            return web.Response(status=resp.status, body=body, headers=headers)
    except _UpstreamError as exc:
        return _comfy_error(exc)
    except (ClientError, asyncio.TimeoutError, OSError):
        return _err(502, "comfy_unreachable")


async def handle_prompt(request):
    return await _forward_json(request, "/prompt", method="POST")


async def handle_queue(request):
    session = request.app["session"]
    try:
        queue = await _fetch_json(session, "/queue", timeout=5.0)
    except _UpstreamError:
        return _err(502, "comfy_unreachable")
    except Exception:
        return _err(502, "comfy_unreachable")
    running = [item[1] for item in queue.get("queue_running") or [] if len(item) > 1]
    pending = [item[1] for item in queue.get("queue_pending") or [] if len(item) > 1]
    return web.json_response({"ok": True, "running": running, "pending": pending})


async def handle_queue_clear(request):
    session = request.app["session"]
    try:
        async with session.post(
            COMFY + "/queue",
            json={"clear": True},
            timeout=ClientTimeout(total=10.0),
        ) as resp:
            await resp.read()
        return web.json_response({"ok": True})
    except (ClientError, asyncio.TimeoutError, OSError):
        return _err(502, "comfy_unreachable")


async def handle_interrupt(request):
    session = request.app["session"]
    try:
        async with session.post(
            COMFY + "/interrupt", timeout=ClientTimeout(total=10.0)
        ) as resp:
            await resp.read()
        return web.json_response({"ok": True})
    except (ClientError, asyncio.TimeoutError, OSError):
        return _err(502, "comfy_unreachable")


async def _all_history(session):
    try:
        history = await _fetch_json(session, "/history", timeout=30.0)
    except _UpstreamError:
        raise
    except Exception:
        raise
    return history if isinstance(history, dict) else {}


async def handle_history(request):
    session = request.app["session"]
    try:
        history = await _all_history(session)
    except _UpstreamError:
        return _err(502, "comfy_unreachable")
    except Exception:
        return _err(502, "comfy_unreachable")
    raw_limit = request.query.get("limit", "50")
    try:
        limit = max(1, min(200, int(raw_limit)))
    except ValueError:
        limit = 50
    items = []
    for prompt_id, record in history.items():
        item = _history_item(prompt_id, record)
        if item is not None:
            items.append(item)
    items.sort(key=lambda item: item.get("created") or 0, reverse=True)
    return web.json_response({"ok": True, "items": items[:limit]})


async def handle_history_one(request):
    session = request.app["session"]
    prompt_id = request.match_info.get("prompt_id", "")
    try:
        history = await _all_history(session)
    except _UpstreamError:
        return _err(502, "comfy_unreachable")
    except Exception:
        return _err(502, "comfy_unreachable")
    record = history.get(prompt_id)
    item = _history_item(prompt_id, record) if record is not None else None
    if item is None:
        return _err(404, "not_found")
    return web.json_response(item)


async def handle_view(request):
    session = request.app["session"]
    query = dict(request.query)
    query.setdefault("type", "output")
    if not query.get("filename"):
        return _err(404, "not_found")
    url = COMFY + "/view?" + urllib.parse.urlencode(query)
    try:
        upstream = await session.get(url, timeout=ClientTimeout(total=120.0))
    except (ClientError, asyncio.TimeoutError, OSError):
        return _err(502, "comfy_unreachable")
    try:
        if upstream.status != 200:
            await upstream.read()
            return _err(404, "not_found")
        response = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": upstream.headers.get("Content-Type", "image/png"),
                "Cache-Control": "no-store",
            },
        )
        await response.prepare(request)
        async for chunk in upstream.content.iter_chunked(64 * 1024):
            await response.write(chunk)
        await response.write_eof()
        return response
    finally:
        upstream.release()


async def handle_chat_completions(request):
    try:
        raw = await request.read()
        if len(raw) > 256 * 1024:
            return _err(413, "chat_request_too_large")
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("payload")
        messages = payload.get("messages")
        if not isinstance(messages, list) or not 1 <= len(messages) <= 40:
            raise ValueError("messages")
        clean_messages = []
        total_chars = 0
        for message in messages:
            if not isinstance(message, dict):
                raise ValueError("message")
            role = message.get("role")
            content = message.get("content")
            if role not in ("system", "user", "assistant") or not isinstance(content, str):
                raise ValueError("message")
            if role != "assistant" and not content.strip():
                raise ValueError("content")
            total_chars += len(content)
            clean_messages.append({"role": role, "content": content})
        if total_chars > 24000:
            return _err(413, "chat_context_too_large")

        def number(name, default, minimum, maximum):
            value = payload.get(name, default)
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not minimum <= value <= maximum):
                raise ValueError(name)
            return value

        body = {
            "model": "qwen3.8-27b",
            "messages": clean_messages,
            "stream": True,
            "max_tokens": int(number("max_tokens", 1024, 1, 1024)),
            "temperature": number("temperature", 1.0, 0.0, 2.0),
            "top_p": number("top_p", 0.95, 0.0, 1.0),
            "top_k": int(number("top_k", 20, 0, 200)),
            "min_p": number("min_p", 0.0, 0.0, 1.0),
        }
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return _err(400, "invalid_chat_request")

    session = request.app["session"]
    response = None
    try:
        async with session.post(
            LLAMA + "/v1/chat/completions",
            json=body,
            timeout=ClientTimeout(total=None, sock_connect=10.0, sock_read=None),
        ) as upstream:
            if upstream.status != 200:
                await upstream.read()
                return _err(502, "chat_upstream")
            response = web.StreamResponse(
                status=200,
                headers={
                    "Content-Type": "text/event-stream; charset=utf-8",
                    "Cache-Control": "no-store",
                    "X-Accel-Buffering": "no",
                },
            )
            await response.prepare(request)
            async for chunk in upstream.content.iter_any():
                await response.write(chunk)
            await response.write_eof()
            return response
    except asyncio.CancelledError:
        raise
    except (ClientError, asyncio.TimeoutError, OSError):
        if response is not None and response.prepared:
            return response
        return _err(502, "chat_unavailable")


async def handle_ws(request):
    session = request.app["session"]
    client_id = (request.query.get("clientId") or "anima").strip()[:128]
    ws_client = web.WebSocketResponse(heartbeat=30.0, max_msg_size=0)
    await ws_client.prepare(request)
    backend_url = COMFY + "/ws?clientId=" + urllib.parse.quote(client_id, safe="")
    try:
        ws_backend = await session.ws_connect(
            backend_url, heartbeat=30.0, max_msg_size=0
        )
    except (ClientError, asyncio.TimeoutError, OSError):
        await ws_client.close()
        return ws_client

    async def client_to_backend():
        async for message in ws_client:
            if message.type == WSMsgType.TEXT:
                await ws_backend.send_str(message.data)
            elif message.type == WSMsgType.BINARY:
                await ws_backend.send_bytes(message.data)
            else:
                break

    async def backend_to_client():
        async for message in ws_backend:
            if message.type == WSMsgType.TEXT:
                await ws_client.send_str(message.data)
            elif message.type == WSMsgType.BINARY:
                await ws_client.send_bytes(message.data)
            else:
                break

    tasks = [
        asyncio.ensure_future(client_to_backend()),
        asyncio.ensure_future(backend_to_client()),
    ]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if not ws_backend.closed:
            await ws_backend.close()
        if not ws_client.closed:
            await ws_client.close()
    return ws_client


# ---------------------------------------------------------------- app


def build_app():
    app = web.Application(middlewares=[auth_middleware], client_max_size=32 * 1024 * 1024)
    app.router.add_get(HEALTH_PATH, handle_health)
    app.router.add_get("/anima/v1/info", handle_info)
    app.router.add_post("/prompt", handle_prompt)
    app.router.add_get("/anima/v1/queue", handle_queue)
    app.router.add_post("/anima/v1/queue/clear", handle_queue_clear)
    app.router.add_post("/anima/v1/interrupt", handle_interrupt)
    app.router.add_get("/anima/v1/history", handle_history)
    app.router.add_get("/anima/v1/history/{prompt_id}", handle_history_one)
    app.router.add_post("/anima/v1/chat/completions", handle_chat_completions)
    app.router.add_get("/view", handle_view)
    app.router.add_get("/ws", handle_ws)
    return app


async def run(args):
    global TOKEN, COMFY, COMFY_ROOT, LLAMA, RUNTIME_STATE
    TOKEN = args.token or os.environ.get("ANIMA_TOKEN", "")
    if not TOKEN:
        sys.stderr.write("missing token: pass --token or set ANIMA_TOKEN\n")
        return 2
    if args.comfy:
        COMFY = args.comfy.rstrip("/")
    if args.comfy_root:
        COMFY_ROOT = args.comfy_root
    if args.llama:
        LLAMA = args.llama.rstrip("/")
    if args.runtime_state:
        RUNTIME_STATE = args.runtime_state
    _probe_device()

    app = build_app()
    app["session"] = ClientSession()
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, args.host, args.port)
    await site.start()
    print(
        "anima-gateway v%s listening on http://%s:%d (comfy=%s, llama=%s)"
        % (GATEWAY_VERSION, args.host, args.port, COMFY, LLAMA),
        flush=True,
    )
    try:
        await asyncio.Event().wait()
    finally:
        await app["session"].close()
        await runner.cleanup()
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Anima token-auth gateway for ComfyUI and llama.cpp")
    parser.add_argument("--token", default="", help="bearer token (or env ANIMA_TOKEN)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--comfy", default="", help="ComfyUI base URL")
    parser.add_argument("--comfy-root", default="", help="ComfyUI install dir")
    parser.add_argument("--llama", default="", help="llama.cpp base URL")
    parser.add_argument("--runtime-state", default="", help="deployment runtime state JSON")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
'''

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

# =============================================================================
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
