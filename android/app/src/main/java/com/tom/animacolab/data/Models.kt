package com.tom.animacolab.data

/** 连接配置：Cloudflare 隧道地址 + 鉴权 token */
data class Config(
    val baseUrl: String = "",
    val token: String = "",
) {
    val configured: Boolean get() = baseUrl.isNotBlank() && token.isNotBlank()
}

data class ModelArtifact(
    val role: String,
    val kind: String,
    val subdirectory: String,
    val filename: String,
    val url: String = "",
    val minBytes: Long = 0,
)

data class ModelCapabilities(
    val negativePrompt: Boolean = true,
    val modelOnlyLora: Boolean = true,
)

/** 模型目录条目；具体权重文件由 ModelSelection 单独标识。 */
data class ModelPreset(
    val id: String,
    val match: List<String>,
    val display: String,
    val desc: String,
    val steps: Int,
    val cfg: Double,
    val sampler: String,
    val scheduler: String,
    val qualityPositive: String,
    val negativePreset: String,
    val sizes: List<Pair<Int, Int>>,
    val recommended: Boolean = false,
    val workflowId: String = "anima-qwen-v1",
    val modelKind: String = "unet",
    val modelFile: String = "",
    val artifacts: List<ModelArtifact> = emptyList(),
    val denoise: Double = 1.0,
    val autoQuality: Boolean = true,
    val autoNegative: Boolean = true,
    val capabilities: ModelCapabilities = ModelCapabilities(),
    val accelerators: List<String> = listOf("t4", "tpu"),
    val deployable: Boolean = true,
) {
    val downloadable: Boolean
        get() = deployable && artifacts.any { it.role == "model" } &&
            artifacts.all { it.url.isNotBlank() && it.minBytes > 0 }

    fun matches(filename: String): Boolean =
        modelFile.equals(filename, ignoreCase = true) ||
            match.any { it.isNotBlank() && filename.contains(it, ignoreCase = true) }
}

data class ChatModelPreset(
    val id: String,
    val display: String,
    val desc: String,
    val runtime: String,
    val modelFile: String,
    val artifacts: List<ModelArtifact>,
    val context: Int,
    val maxOutput: Int,
    val temperature: Double,
    val topP: Double,
    val topK: Int,
    val minP: Double,
    val recommended: Boolean = false,
    val accelerators: List<String> = listOf("t4"),
    val deployable: Boolean = true,
) {
    val downloadable: Boolean
        get() = deployable && runtime == "llama_cpp" && artifacts.any { it.role == "model" } &&
            artifacts.all { it.url.isNotBlank() && it.minBytes > 0 }
}

data class ModelSelection(val profileId: String, val artifactName: String) {
    val key: String get() = "$profileId\n$artifactName"
}

data class AvailableModel(
    val preset: ModelPreset,
    val artifactName: String,
    val modelKind: String,
    val missingDependencies: List<String>,
) {
    val selection: ModelSelection get() = ModelSelection(preset.id, artifactName)
}

data class ResolvedModel(
    val preset: ModelPreset,
    val artifactName: String,
    val modelKind: String,
    val textEncoder: String,
    val vae: String,
)

sealed interface ModelResolution {
    data class Ready(val model: ResolvedModel) : ModelResolution
    data class Error(val message: String) : ModelResolution
}

data class Health(
    val ok: Boolean,
    val comfy: Boolean,
    val running: Int,
    val pending: Int,
    val device: String?,
    val vramTotalGb: Double?,
    val chat: Boolean = false,
    val mode: String = "image",
    val target: String = "",
    val status: String = "",
)

data class ServerInfo(
    val unets: List<String>,
    val loras: List<String>,
    val vaes: List<String>,
    val textEncoders: List<String>,
    val samplers: List<String>,
    val schedulers: List<String>,
    val defaultUnet: String?,
    val defaultVae: String?,
    val defaultTextEncoder: String?,
    val device: String?,
    val vramTotalGb: Double?,
    val queue: QueueStatus,
    val checkpoints: List<String> = emptyList(),
)

data class QueueStatus(val running: Int, val pending: Int)

data class GenParams(
    val positive: String,
    val negative: String,
    val steps: Int,
    val cfg: Double,
    val sampler: String,
    val scheduler: String,
    val width: Int,
    val height: Int,
    val batch: Int,
    val seed: Long,
    val lora: String? = null,
    val loraStrength: Float = 1.0f,
    val denoise: Double = 1.0,
    val filenamePrefix: String = "animacolab",
)

data class ImageRef(val filename: String, val subfolder: String, val type: String)

data class HistoryParams(
    val model: String = "",
    val profileId: String = "",
    val workflowId: String = "",
    val artifact: String = "",
    val textEncoder: String = "",
    val vae: String = "",
    val lora: String? = null,
    val loraStrength: Float = 1.0f,
    val positive: String = "",
    val negative: String = "",
    val seed: Long = 0,
    val steps: Int = 0,
    val cfg: Double = 0.0,
    val sampler: String = "",
    val scheduler: String = "",
    val width: Int = 0,
    val height: Int = 0,
    val batch: Int = 1,
)

data class HistoryItem(
    val promptId: String,
    val images: List<ImageRef>,
    val created: Long,
    val params: HistoryParams?,
) {
    val firstImage: ImageRef? get() = images.firstOrNull()
}

data class Tag(val en: String, val zh: String, val artist: Boolean = false)

data class TagCategory(val id: String, val zh: String, val tags: List<Tag>)

data class PromptTemplate(
    val id: String,
    val name: String,
    val model: String? = null,
    val artifact: String? = null,
    val prompt: String,
    val negative: String = "",
    val steps: Int? = null,
    val cfg: Double? = null,
    val sampler: String? = null,
    val scheduler: String? = null,
    val width: Int? = null,
    val height: Int? = null,
    val note: String? = null,
    val user: Boolean = false,
)

data class Snippet(val id: String, val name: String, val text: String, val kind: String)

data class NegativePreset(val id: String, val name: String, val text: String)

sealed interface ConnectionState {
    data object NotConfigured : ConnectionState
    data object Checking : ConnectionState
    data class Ready(val health: Health, val info: ServerInfo?) : ConnectionState
    data class Error(val message: String) : ConnectionState
}

sealed interface JobState {
    data object Idle : JobState
    data class Submitting(val startedAt: Long) : JobState
    data class Queued(val promptId: String, val startedAt: Long) : JobState
    data class Running(
        val promptId: String,
        val step: Int,
        val max: Int,
        val startedAt: Long,
        val node: String? = null,
    ) : JobState

    data class Success(val promptId: String, val item: HistoryItem, val elapsedMs: Long) : JobState
    data class Failed(val message: String) : JobState
}

/** 生成页表单的全部可编辑状态 */
data class FormState(
    val modelId: String = "base",
    val modelArtifact: String = "",
    val textEncoder: String = "",
    val vae: String = "",
    val positive: String = "",
    val negative: String = "",
    val steps: Int = 30,
    val cfg: Double = 4.5,
    val sampler: String = "er_sde",
    val scheduler: String = "simple",
    val width: Int = 1024,
    val height: Int = 1024,
    val batch: Int = 1,
    val seedText: String = "",
    val seedLocked: Boolean = false,
    val autoQuality: Boolean = true,
    val autoNegative: Boolean = true,
    val lora: String? = null,
    val loraStrength: Float = 1.0f,
)
