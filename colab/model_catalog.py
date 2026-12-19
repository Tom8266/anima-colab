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
