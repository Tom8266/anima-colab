package com.tom.animacolab.data

import org.json.JSONArray
import org.json.JSONObject

object ModelCatalogParser {
    fun parse(raw: String): List<ModelPreset> {
        val root = JSONObject(raw)
        require(root.optInt("version") == 2) { "模型目录版本不受支持" }
        val models = root.optJSONArray("models") ?: throw IllegalArgumentException("模型目录缺少 models")
        val result = (0 until models.length()).map { index ->
            val item = models.optJSONObject(index) ?: throw IllegalArgumentException("模型条目格式错误")
            parsePreset(item)
        }
        require(result.isNotEmpty()) { "模型目录为空" }
        require(result.map { it.id }.distinct().size == result.size) { "模型 ID 重复" }
        require(result.count { it.recommended } == 1) { "模型目录必须且只能有一个推荐模型" }
        require(result.any { it.id == "generic" }) { "模型目录缺少 generic" }
        return result
    }

    fun parseChatModels(raw: String): List<ChatModelPreset> {
        val models = JSONObject(raw).optJSONArray("chatModels") ?: return emptyList()
        val result = (0 until models.length()).map { index ->
            val item = models.optJSONObject(index) ?: throw IllegalArgumentException("聊天模型条目格式错误")
            val defaults = item.optJSONObject("defaults") ?: throw IllegalArgumentException("聊天模型缺少 defaults")
            ChatModelPreset(
                id = item.optString("id"),
                display = item.optString("display", item.optString("id")),
                desc = item.optString("desc"),
                runtime = item.optString("runtime"),
                modelFile = item.optJSONObject("model")?.optString("filename").orEmpty(),
                artifacts = parseArtifacts(item),
                context = defaults.optInt("context", 4096),
                maxOutput = defaults.optInt("maxOutput", 1024),
                temperature = defaults.optDouble("temperature", 1.0),
                topP = defaults.optDouble("topP", 0.95),
                topK = defaults.optInt("topK", 20),
                minP = defaults.optDouble("minP", 0.0),
                recommended = item.optBoolean("recommended", false),
                accelerators = item.optJSONArray("accelerators").stringList(),
                deployable = item.optBoolean("deployable", true),
            )
        }
        require(result.map { it.id }.all { it.isNotBlank() }) { "聊天模型 ID 不能为空" }
        require(result.map { it.id }.distinct().size == result.size) { "聊天模型 ID 重复" }
        require(result.isEmpty() || result.count { it.recommended } == 1) { "聊天模型必须且只能有一个推荐模型" }
        return result
    }

    private fun parsePreset(item: JSONObject): ModelPreset {
        val defaults = item.optJSONObject("defaults") ?: throw IllegalArgumentException("模型缺少 defaults")
        val policy = item.optJSONObject("promptPolicy") ?: JSONObject()
        val capabilities = item.optJSONObject("capabilities") ?: JSONObject()
        val model = item.optJSONObject("model") ?: JSONObject()
        val artifacts = parseArtifacts(item)
        return ModelPreset(
            id = item.optString("id"),
            match = model.optJSONArray("aliases").stringList(),
            display = item.optString("display", item.optString("id")),
            desc = item.optString("desc"),
            steps = defaults.optInt("steps", 30),
            cfg = defaults.optDouble("cfg", 4.5),
            sampler = defaults.optString("sampler", "er_sde"),
            scheduler = defaults.optString("scheduler", "simple"),
            qualityPositive = policy.optString("qualityPositive"),
            negativePreset = policy.optString("negativePreset", "generic"),
            sizes = defaults.optJSONArray("sizes").sizeList(),
            recommended = item.optBoolean("recommended", false),
            workflowId = item.optString("workflowId"),
            modelKind = model.optString("kind", "unet"),
            modelFile = model.optString("filename"),
            artifacts = artifacts,
            denoise = defaults.optDouble("denoise", 1.0),
            autoQuality = policy.optBoolean("autoQuality", true),
            autoNegative = policy.optBoolean("autoNegative", true),
            capabilities = ModelCapabilities(
                negativePrompt = capabilities.optBoolean("negativePrompt", true),
                modelOnlyLora = capabilities.optBoolean("modelOnlyLora", true),
            ),
            accelerators = item.optJSONArray("accelerators").stringList(),
            deployable = item.optBoolean("deployable", true),
        )
    }

    private fun parseArtifacts(item: JSONObject): List<ModelArtifact> =
        item.optJSONArray("artifacts")?.let { array ->
            (0 until array.length()).mapNotNull { index ->
                array.optJSONObject(index)?.let { artifact ->
                    ModelArtifact(
                        role = artifact.optString("role"),
                        kind = artifact.optString("kind"),
                        subdirectory = artifact.optString("subdirectory"),
                        filename = artifact.optString("filename"),
                        url = artifact.optString("url"),
                        minBytes = artifact.optLong("minBytes"),
                    )
                }
            }
        }.orEmpty()

    private fun JSONArray?.stringList(): List<String> =
        if (this == null) emptyList() else (0 until length()).mapNotNull { index ->
            optString(index).takeIf { it.isNotBlank() }
        }

    private fun JSONArray?.sizeList(): List<Pair<Int, Int>> {
        if (this == null) return emptyList()
        val sizes = (0 until length()).mapNotNull { index ->
            optJSONArray(index)?.takeIf { it.length() >= 2 }?.let { size ->
                size.optInt(0) to size.optInt(1)
            }
        }.filter { it.first > 0 && it.second > 0 }
        return sizes.ifEmpty { listOf(1024 to 1024) }
    }
}

object ModelResolver {
    fun available(info: ServerInfo?, presets: List<ModelPreset>): List<AvailableModel> {
        if (info == null) return emptyList()
        val generic = presets.firstOrNull { it.id == "generic" }
        val installed = info.unets.map { "unet" to it } + info.checkpoints.map { "checkpoint" to it }
        return installed.distinctBy { it.first + "\n" + it.second }.mapNotNull { (kind, filename) ->
            if (filename.isBlank()) return@mapNotNull null
            val preset = matchPreset(filename, kind, presets) ?: generic ?: return@mapNotNull null
            val missing = missingDependencies(preset, info)
            AvailableModel(preset, filename, kind, missing)
        }
    }

    fun resolve(
        selection: ModelSelection,
        info: ServerInfo?,
        presets: List<ModelPreset>,
        textEncoderOverride: String = "",
        vaeOverride: String = "",
    ): ModelResolution {
        val models = available(info, presets)
        val candidates = models.filter { it.preset.id == selection.profileId }
        val selected = if (selection.artifactName.isBlank()) {
            candidates.firstOrNull { it.preset.modelFile == it.artifactName } ?: candidates.firstOrNull()
        } else {
            candidates.firstOrNull { it.artifactName == selection.artifactName }
        } ?: return ModelResolution.Error("所选模型未安装或已被移除，请重新选择")
        if (selected.preset.workflowId == "anima-qwen-v1" && selected.modelKind != "unet") {
            return ModelResolution.Error("Anima Qwen 工作流暂不支持 ${selected.modelKind} 模型")
        }
        val declaredTextEncoder = selected.preset.artifacts.firstOrNull { it.role == "textEncoder" }?.filename.orEmpty()
        val declaredVae = selected.preset.artifacts.firstOrNull { it.role == "vae" }?.filename.orEmpty()
        val textEncoder = textEncoderOverride.ifBlank { declaredTextEncoder }
        val vae = vaeOverride.ifBlank { declaredVae }
        if (textEncoder.isBlank() || vae.isBlank()) {
            return ModelResolution.Error("模型目录未声明完整的文本编码器和 VAE")
        }
        val missing = selected.missingDependencies
            .filter { it != declaredTextEncoder && it != declaredVae }
            .toMutableList()
        if (info != null && textEncoder !in info.textEncoders) missing += textEncoder
        if (info != null && vae !in info.vaes) missing += vae
        if (missing.isNotEmpty()) {
            return ModelResolution.Error(
                "模型「${selected.preset.display}」缺少依赖：${missing.distinct().joinToString("、")}",
            )
        }
        return ModelResolution.Ready(
            ResolvedModel(selected.preset, selected.artifactName, selected.modelKind, textEncoder, vae),
        )
    }

    private fun matchPreset(filename: String, kind: String, presets: List<ModelPreset>): ModelPreset? {
        val candidates = presets.withIndex().filter { (_, preset) ->
            preset.id != "generic" && preset.modelKind.equals(kind, ignoreCase = true) && preset.matches(filename)
        }
        val exact = candidates.firstOrNull { it.value.modelFile.equals(filename, ignoreCase = true) }
        if (exact != null) return exact.value
        return candidates.mapNotNull { indexed ->
            val longestAlias = indexed.value.match
                .filter { alias -> alias.isNotBlank() && filename.contains(alias, ignoreCase = true) }
                .maxOfOrNull { it.length } ?: return@mapNotNull null
            Triple(indexed.index, longestAlias, indexed.value)
        }.sortedWith(compareByDescending<Triple<Int, Int, ModelPreset>> { it.second }.thenBy { it.first })
            .firstOrNull()?.third
    }

    private fun missingDependencies(preset: ModelPreset, info: ServerInfo): List<String> =
        preset.artifacts.mapNotNull { artifact ->
            val installed = when (artifact.role) {
                "textEncoder" -> info.textEncoders
                "vae" -> info.vaes
                else -> return@mapNotNull null
            }
            artifact.filename.takeIf { it !in installed }
        }
}
