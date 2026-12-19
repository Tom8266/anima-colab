package com.tom.animacolab

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.tom.animacolab.data.ApiException
import com.tom.animacolab.data.Assets
import com.tom.animacolab.data.AvailableModel
import com.tom.animacolab.data.ChatModelPreset
import com.tom.animacolab.data.ComfyClient
import com.tom.animacolab.data.Config
import com.tom.animacolab.data.ConfigStore
import com.tom.animacolab.data.ConnectionState
import com.tom.animacolab.data.FormState
import com.tom.animacolab.data.GenParams
import com.tom.animacolab.data.HistoryItem
import com.tom.animacolab.data.ImageLoader
import com.tom.animacolab.data.ImageRef
import com.tom.animacolab.data.JobState
import com.tom.animacolab.data.LocalImageStore
import com.tom.animacolab.data.MediaSaver
import com.tom.animacolab.data.ModelPreset
import com.tom.animacolab.data.ModelResolution
import com.tom.animacolab.data.ModelResolver
import com.tom.animacolab.data.ModelSelection
import com.tom.animacolab.data.NegativePreset
import com.tom.animacolab.data.Pairing
import com.tom.animacolab.data.PromptBuilder
import com.tom.animacolab.data.PromptTemplate
import com.tom.animacolab.data.QueueStatus
import com.tom.animacolab.data.ServerInfo
import com.tom.animacolab.data.Snippet
import com.tom.animacolab.data.Tag
import com.tom.animacolab.data.TagCategory
import com.tom.animacolab.data.ThemeMode
import com.tom.animacolab.data.WorkflowRegistry
import com.tom.animacolab.colab.ColabAccelerator
import com.tom.animacolab.colab.ColabSessionManager
import com.tom.animacolab.colab.ColabSessionStore
import com.tom.animacolab.colab.DeploymentTarget
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import okhttp3.WebSocket
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

data class UiState(
    val config: Config = Config(),
    val connection: ConnectionState = ConnectionState.NotConfigured,
    val info: ServerInfo? = null,
    val form: FormState = FormState(),
    val presets: List<ModelPreset> = emptyList(),
    val chatPresets: List<ChatModelPreset> = emptyList(),
    val modelCatalogError: String? = null,
    val tagCategories: List<TagCategory> = emptyList(),
    val snippets: List<Snippet> = emptyList(),
    val templates: List<PromptTemplate> = emptyList(),
    val negativePresets: List<NegativePreset> = emptyList(),
    val job: JobState = JobState.Idle,
    val serverQueue: QueueStatus = QueueStatus(0, 0),
    val history: List<HistoryItem> = emptyList(),
    val historyLoading: Boolean = false,
    val historyError: String? = null,
    val viewerItem: HistoryItem? = null,
    val viewerRef: ImageRef? = null,
    val viewerLoading: Boolean = false,
    val savingImage: Boolean = false,
    val message: String? = null,
    val session: ColabSessionManager.State = ColabSessionManager.State.Off,
    val deployLogs: List<String> = emptyList(),
    val colabAccelerator: ColabAccelerator = ColabAccelerator.T4,
    val deployTarget: DeploymentTarget = DeploymentTarget.Image,
    val deployModelIds: Set<String> = setOf("base"),
    val chatModelId: String = "qwen3.8-27b",
    val googleLoggedIn: Boolean = false,
    val authUrlToOpen: String? = null,
    val autoDownload: Boolean = true,
    val backgroundKeepalive: Boolean = true,
    val themeMode: ThemeMode = ThemeMode.System,
    val dynamicColor: Boolean = false,
    val chatBusy: Boolean = false,
) {
    val availableModels: List<AvailableModel> get() = buildAvailable(info, presets)
    val currentPreset: ModelPreset? get() = presets.firstOrNull { it.id == form.modelId }
    val imageReady: Boolean get() = (connection as? ConnectionState.Ready)?.health?.let {
        it.comfy && it.mode == DeploymentTarget.Image.id && it.status != "switching"
    } == true
    val chatReady: Boolean get() = (connection as? ConnectionState.Ready)?.health?.let {
        it.chat && it.mode == DeploymentTarget.Chat.id && it.status != "switching"
    } == true

    companion object {
        fun buildAvailable(info: ServerInfo?, presets: List<ModelPreset>): List<AvailableModel> =
            ModelResolver.available(info, presets)
    }
}

class AppViewModel(app: Application) : AndroidViewModel(app) {

    private val store = ConfigStore(app)
    private val assets = Assets(app)
    private val client = ComfyClient()
    private val loader = ImageLoader(client)
    private val localImages = LocalImageStore(app)
    private val animaApp = app as AnimaApplication
    private val googleAuth = animaApp.auth
    private val colabSessionStore = animaApp.colabSessionStore
    private val colabSession = animaApp.sessionManager

    private val _state = MutableStateFlow(UiState())
    val state: StateFlow<UiState> = _state.asStateFlow()

    private var jobTracker: Job? = null
    private var ws: WebSocket? = null
    private var jobPid: String? = null
    private var jobStartedAt: Long = 0L
    private var jobCompleted = false
    private var activeGraph: JSONObject? = null

    init {
        val config = Config(store.baseUrl, store.token)
        val form = store.loadForm()
        _state.update { s ->
            s.copy(
                config = config,
                form = form,
                presets = assets.presets,
                chatPresets = assets.chatPresets,
                modelCatalogError = assets.modelError,
                tagCategories = assets.tagCategories,
                snippets = assets.snippets,
                negativePresets = assets.negativePresets,
                templates = assets.templates + store.userTemplates(),
                autoDownload = store.autoDownload,
                backgroundKeepalive = store.backgroundKeepalive,
                themeMode = store.themeMode,
                dynamicColor = store.dynamicColor,
                colabAccelerator = ColabAccelerator.fromId(colabSessionStore.accelerator),
                deployTarget = DeploymentTarget.fromId(colabSessionStore.deploymentTarget),
                deployModelIds = colabSessionStore.modelIds,
                chatModelId = colabSessionStore.chatModelId,
                connection = if (config.configured) ConnectionState.Checking else ConnectionState.NotConfigured,
            )
        }
        if (config.configured) connect()

        viewModelScope.launch {
            colabSession.state.collect { st ->
                _state.update { it.copy(session = st) }
                if (st is ColabSessionManager.State.Ready) connect()
            }
        }
        viewModelScope.launch {
            colabSession.logs.collect { logs -> _state.update { it.copy(deployLogs = logs) } }
        }
        viewModelScope.launch {
            animaApp.chatBusy.collect { busy -> _state.update { it.copy(chatBusy = busy) } }
        }
        viewModelScope.launch {
            colabSession.pair.collect { pair ->
                if (pair != null) {
                    store.baseUrl = pair.baseUrl
                    store.token = pair.token
                    store.sessionManaged = true
                    _state.update {
                        it.copy(
                            config = Config(pair.baseUrl, pair.token),
                            googleLoggedIn = googleAuth.isLoggedIn(),
                        )
                    }
                    connect()
                }
            }
        }
        _state.update { it.copy(googleLoggedIn = googleAuth.isLoggedIn()) }
    }

    fun imageLoader(): ImageLoader = loader

    // ---------------- 连接 ----------------

    fun connect() {
        val config = _state.value.config
        if (!config.configured) {
            _state.update { it.copy(connection = ConnectionState.NotConfigured) }
            return
        }
        _state.update { it.copy(connection = ConnectionState.Checking) }
        viewModelScope.launch {
            try {
                val health = client.health(config.baseUrl, config.token)
                if (!health.comfy && !health.chat) {
                    val reason = if (health.mode == "switching" || health.status == "switching") {
                        "Colab 正在切换运行模式，请稍候再刷新"
                    } else {
                        "Colab 推理服务还没就绪，等部署脚本跑完再试"
                    }
                    _state.update {
                        it.copy(
                            connection = ConnectionState.Error(reason),
                            serverQueue = QueueStatus(health.running, health.pending),
                        )
                    }
                    return@launch
                }
                val info = if (health.comfy) {
                    runCatching { client.info(config.baseUrl, config.token) }.getOrNull()
                } else {
                    null
                }
                _state.update { s ->
                    val available = UiState.buildAvailable(info, s.presets)
                    val selected = if (s.form.modelArtifact.isBlank()) {
                        available.firstOrNull {
                            it.preset.id == s.form.modelId && it.preset.modelFile == it.artifactName
                        } ?: available.firstOrNull { it.preset.id == s.form.modelId }
                    } else {
                        available.firstOrNull {
                            it.preset.id == s.form.modelId && it.artifactName == s.form.modelArtifact
                        }
                    }
                    val migratedForm = if (s.form.modelArtifact.isBlank() && selected != null) {
                        s.form.copy(modelArtifact = selected.artifactName)
                    } else {
                        s.form
                    }
                    s.copy(
                        connection = ConnectionState.Ready(health, info),
                        info = info,
                        serverQueue = QueueStatus(health.running, health.pending),
                        form = migratedForm,
                    )
                }
                store.saveForm(_state.value.form)
                if (colabSessionStore.hasPair && colabSessionStore.pairUrl == config.baseUrl) {
                    colabSession.resumeIfSessionExists()
                }
            } catch (e: ApiException) {
                _state.update { it.copy(connection = ConnectionState.Error(e.userMessage)) }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                _state.update {
                    it.copy(connection = ConnectionState.Error("连接 Colab 失败，请检查网络/代理后重试"))
                }
            }
        }
    }

    /** App 回到前台：连接异常/未配对时自动重连，并刷新历史 */
    fun onAppResume() {
        val s = _state.value
        if (s.config.configured && (s.connection is ConnectionState.Error || s.connection is ConnectionState.NotConfigured)) {
            connect()
        }
        if (s.config.configured && s.history.isEmpty()) {
            refreshHistory()
        }
    }

    fun pastePair(raw: String) {
        val pair = Pairing.parse(raw)
        if (pair == null) {
            message("配对信息格式不对，应为 https://...|token")
            return
        }
        store.baseUrl = pair.baseUrl
        store.token = pair.token
        store.sessionManaged = false
        _state.update { it.copy(config = Config(pair.baseUrl, pair.token)) }
        message("已保存配对信息，正在连接…")
        connect()
    }

    fun setConfig(url: String, token: String) {
        val u = url.trim().trimEnd('/')
        val t = token.trim()
        store.baseUrl = u
        store.token = t
        _state.update { it.copy(config = Config(u, t)) }
        if (u.isNotBlank() && t.isNotBlank()) {
            connect()
        } else {
            _state.update { it.copy(connection = ConnectionState.NotConfigured) }
        }
    }

    fun clearConfig() {
        store.baseUrl = ""
        store.token = ""
        store.sessionManaged = false
        _state.update { it.copy(config = Config(), connection = ConnectionState.NotConfigured, info = null) }
        message("已清除配对信息")
    }

    fun setAutoDownload(enabled: Boolean) {
        store.autoDownload = enabled
        _state.update { it.copy(autoDownload = enabled) }
    }

    fun setBackgroundKeepalive(enabled: Boolean) {
        store.backgroundKeepalive = enabled
        colabSession.setBackgroundKeepaliveEnabled(enabled)
        _state.update { it.copy(backgroundKeepalive = enabled) }
    }

    // ---------------- 外观 ----------------

    fun setThemeMode(mode: ThemeMode) {
        store.themeMode = mode
        _state.update { it.copy(themeMode = mode) }
    }

    fun setDynamicColor(enabled: Boolean) {
        store.dynamicColor = enabled
        _state.update { it.copy(dynamicColor = enabled) }
    }

    // ---------------- 一键 Colab 会话 ----------------

    fun beginGoogleLogin() {
        runCatching { googleAuth.buildAuthUrl() }
            .onSuccess { url -> _state.update { it.copy(authUrlToOpen = url) } }
            .onFailure { message("生成 Google 授权链接失败：${it.message}") }
    }

    fun consumeAuthUrl() = _state.update { it.copy(authUrlToOpen = null) }

    fun completeGoogleLogin(rawCode: String) {
        viewModelScope.launch {
            try {
                googleAuth.exchangeCode(rawCode)
                _state.update { it.copy(googleLoggedIn = true) }
                message("Google 登录成功，可以一键启动 Colab 了")
            } catch (e: Exception) {
                message(e.message ?: "登录失败")
            }
        }
    }

    fun logoutGoogle() {
        viewModelScope.launch {
            if (colabSession.isBusy) colabSession.cancelStart()
            if (colabSessionStore.hasPair) {
                colabSession.stop()
                clearManagedConfig()
            }
            googleAuth.logout()
            _state.update { it.copy(googleLoggedIn = false, session = ColabSessionManager.State.Off) }
            message("已退出 Google")
        }
    }

    fun setColabAccelerator(accelerator: ColabAccelerator) {
        if (accelerator == _state.value.colabAccelerator) return
        if (_state.value.deployTarget == DeploymentTarget.Chat && accelerator.isTpu) {
            message("Qwen 聊天使用 T4；切到生图模式后可选择 TPU")
            return
        }
        val session = _state.value.session
        if (colabSession.isBusy || session is ColabSessionManager.State.Ready) {
            message("先停止当前 Colab 会话，再切换运行设备")
            return
        }
        val compatibleModels = _state.value.deployModelIds.filter { id ->
            _state.value.presets.firstOrNull { it.id == id }?.accelerators?.contains(accelerator.id) == true
        }.toSet().ifEmpty { setOf("base") }
        colabSessionStore.accelerator = accelerator.id
        colabSessionStore.modelIds = compatibleModels
        _state.update { it.copy(colabAccelerator = accelerator, deployModelIds = compatibleModels) }
        message(if (accelerator.isTpu) "已选 TPU v5e1：首次部署会打 TPU 补丁，首图需编译" else "已切回 T4 GPU")
    }

    fun setDeployModel(modelId: String, enabled: Boolean) {
        val selected = _state.value.deployModelIds.toMutableSet().apply {
            if (enabled) add(modelId) else remove(modelId)
        }
        if (selected.isEmpty()) {
            message("至少选择一个启动时安装的模型")
            return
        }
        colabSessionStore.modelIds = selected
        _state.update { it.copy(deployModelIds = selected) }
        if (_state.value.session is ColabSessionManager.State.Ready) {
            message("模型选择已保存，重启 Colab 后生效")
        }
    }

    fun setDeployTarget(target: DeploymentTarget) {
        if (target == _state.value.deployTarget) return
        if (target == DeploymentTarget.Chat && _state.value.colabAccelerator.isTpu) {
            message("AI 聊天需要 T4，请确认切换到 T4 后再部署")
            return
        }
        colabSessionStore.deploymentTarget = target.id
        _state.update { it.copy(deployTarget = target) }
        val current = _state.value.session
        if (current is ColabSessionManager.State.Ready && current.target != target) {
            message("已选择${target.label}，点击切换按钮后在同一会话部署")
        }
    }

    fun setChatModel(modelId: String) {
        val preset = _state.value.chatPresets.firstOrNull { it.id == modelId && it.downloadable } ?: return
        colabSessionStore.chatModelId = preset.id
        _state.update { it.copy(chatModelId = preset.id) }
    }

    private fun hasActiveImageJob(): Boolean = when (_state.value.job) {
        is JobState.Submitting, is JobState.Queued, is JobState.Running -> true
        else -> false
    }

    fun startColabSession() = startDeployment(_state.value.deployTarget)

    fun startDeployment(target: DeploymentTarget) {
        if (!googleAuth.isLoggedIn()) {
            message("先登录 Google 账号")
            return
        }
        if (hasActiveImageJob()) {
            message("请先等待出图完成或取消当前任务")
            return
        }
        if (_state.value.chatBusy) {
            message("请先在聊天页停止当前回答，再切换运行模式")
            return
        }
        val accelerator = _state.value.colabAccelerator
        if (target == DeploymentTarget.Chat) {
            val preset = _state.value.chatPresets.firstOrNull { it.id == _state.value.chatModelId }
            if (accelerator.isTpu || preset?.downloadable != true || accelerator.id !in preset.accelerators) {
                message("聊天模型缺少下载配置或当前设备不兼容，请选择 T4")
                return
            }
            colabSessionStore.chatModelId = preset.id
        } else {
            val invalid = _state.value.deployModelIds.filter { id ->
                val preset = _state.value.presets.firstOrNull { it.id == id }
                preset?.downloadable != true || accelerator.id !in preset.accelerators
            }
            if (_state.value.deployModelIds.isEmpty() || invalid.isNotEmpty()) {
                message("所选模型缺少下载配置或不兼容当前设备，请重新选择")
                return
            }
            colabSessionStore.modelIds = _state.value.deployModelIds
        }
        colabSessionStore.deploymentTarget = target.id
        _state.update { it.copy(deployTarget = target) }
        colabSession.forgetFailure()
        colabSession.start()
        message("正在${if (target == DeploymentTarget.Chat) "切换到聊天" else "启动生图"}模式（Colab ${accelerator.label}）…")
    }

    fun confirmChatT4() {
        if (!googleAuth.isLoggedIn()) {
            message("先登录 Google 账号")
            return
        }
        if (_state.value.chatBusy) {
            message("请先在聊天页停止当前回答，再切换运行模式")
            return
        }
        if (hasActiveImageJob()) {
            message("请先等待出图完成或取消当前任务")
            return
        }
        viewModelScope.launch {
            if (colabSession.isBusy) colabSession.cancelStart()
            if (colabSessionStore.hasSession || colabSessionStore.hasPair) {
                colabSession.stop()
                clearManagedConfig()
            }
            colabSessionStore.accelerator = ColabAccelerator.T4.id
            colabSessionStore.deploymentTarget = DeploymentTarget.Chat.id
            _state.update {
                it.copy(colabAccelerator = ColabAccelerator.T4, deployTarget = DeploymentTarget.Chat)
            }
            startDeployment(DeploymentTarget.Chat)
        }
    }

    fun cancelColabStart() {
        colabSession.cancelStart()
        message("已取消启动")
    }

    fun stopColabSession() {
        viewModelScope.launch {
            colabSession.stop()
            clearManagedConfig()
            message("已释放 Colab 会话")
        }
    }

    private fun clearManagedConfig() {
        if (!store.sessionManaged) return
        store.baseUrl = ""
        store.token = ""
        store.sessionManaged = false
        _state.update {
            it.copy(
                config = Config(),
                connection = ConnectionState.NotConfigured,
                info = null,
                serverQueue = QueueStatus(0, 0),
            )
        }
    }

    // ---------------- 表单 ----------------

    private fun updateForm(transform: (FormState) -> FormState) {
        _state.update { it.copy(form = transform(it.form)) }
        store.saveForm(_state.value.form)
    }

    fun setPositive(text: String) = updateForm { it.copy(positive = text) }
    fun setNegative(text: String) = updateForm { it.copy(negative = text) }
    fun setSteps(v: Int) = updateForm { it.copy(steps = v.coerceIn(1, 150)) }
    fun setCfg(v: Double) = updateForm { it.copy(cfg = v.coerceIn(0.0, 30.0)) }
    fun setSampler(v: String) = updateForm { it.copy(sampler = v) }
    fun setScheduler(v: String) = updateForm { it.copy(scheduler = v) }
    fun setSize(w: Int, h: Int) = updateForm { it.copy(width = w, height = h) }
    fun setBatch(v: Int) = updateForm { it.copy(batch = v.coerceIn(1, 8)) }
    fun setSeedText(text: String) = updateForm { it.copy(seedText = text.filter { c -> c.isDigit() }) }
    fun toggleSeedLock() = updateForm { it.copy(seedLocked = !it.seedLocked) }
    fun setAutoQuality(v: Boolean) = updateForm { it.copy(autoQuality = v) }
    fun setAutoNegative(v: Boolean) = updateForm { it.copy(autoNegative = v) }
    fun setLora(name: String?, strength: Float = 1.0f) = updateForm { it.copy(lora = name, loraStrength = strength) }

    fun setModel(selectionKey: String) {
        val selected = _state.value.availableModels.firstOrNull { it.selection.key == selectionKey } ?: return
        updateForm { applyPresetToForm(it, selected.preset, selected.artifactName) }
    }

    private fun applyPresetToForm(
        form: FormState,
        preset: ModelPreset?,
        artifactName: String = form.modelArtifact,
    ): FormState {
        if (preset == null) return form
        val size = preset.sizes.firstOrNull()
        return form.copy(
            modelId = preset.id,
            modelArtifact = artifactName,
            textEncoder = "",
            vae = "",
            steps = preset.steps,
            cfg = preset.cfg,
            sampler = preset.sampler,
            scheduler = preset.scheduler,
            width = size?.first ?: form.width,
            height = size?.second ?: form.height,
            autoQuality = preset.autoQuality,
            autoNegative = preset.autoNegative,
            lora = if (preset.capabilities.modelOnlyLora) form.lora else null,
        )
    }

    fun appendTag(text: String, positive: Boolean) {
        val add = text.trim()
        if (add.isBlank()) return
        updateForm { f ->
            if (positive) f.copy(positive = joinPrompt(f.positive, add))
            else f.copy(negative = joinPrompt(f.negative, add))
        }
        message("已加入${if (positive) "正向" else "负向"}提示词")
    }

    fun appendSnippet(text: String, positive: Boolean) = appendTag(text, positive)

    private fun joinPrompt(current: String, add: String): String {
        val base = current.trim().trimEnd(',')
        return if (base.isBlank()) add else "$base, $add"
    }

    fun applyTemplate(template: PromptTemplate) {
        val t = assets.buildTemplate(template)
        val modelId = t.model?.let { id -> _state.value.presets.firstOrNull { it.id == id }?.id }
        val available = _state.value.availableModels
        val selected = available.firstOrNull {
            it.preset.id == modelId && (t.artifact.isNullOrBlank() || it.artifactName == t.artifact)
        }
        val targetModel = when {
            modelId == null -> null
            available.isEmpty() -> modelId
            else -> selected?.preset?.id
        }
        updateForm { f ->
            f.copy(
                positive = t.prompt,
                negative = t.negative.ifBlank { f.negative },
                steps = t.steps ?: f.steps,
                cfg = t.cfg ?: f.cfg,
                sampler = t.sampler ?: f.sampler,
                scheduler = t.scheduler ?: f.scheduler,
                width = t.width ?: f.width,
                height = t.height ?: f.height,
                modelId = targetModel ?: f.modelId,
                modelArtifact = when {
                    selected != null -> selected.artifactName
                    targetModel != null && available.isEmpty() -> t.artifact.orEmpty()
                    else -> f.modelArtifact
                },
                textEncoder = if (targetModel != null) "" else f.textEncoder,
                vae = if (targetModel != null) "" else f.vae,
                autoQuality = false,
                autoNegative = t.negative.isNotBlank(),
            )
        }
        message(if (targetModel != null) "已应用模板「${t.name}」" else "已应用模板「${t.name}」（该模板模型未部署，参数照旧）")
    }

    fun saveCurrentAsTemplate(name: String) {
        val f = _state.value.form
        val t = PromptTemplate(
            id = "user_${System.currentTimeMillis()}",
            name = name.ifBlank { "我的模板" },
            model = f.modelId,
            artifact = f.modelArtifact,
            prompt = f.positive,
            negative = f.negative,
            steps = f.steps,
            cfg = f.cfg,
            sampler = f.sampler,
            scheduler = f.scheduler,
            width = f.width,
            height = f.height,
            user = true,
        )
        store.saveUserTemplate(t)
        _state.update { it.copy(templates = assets.templates + store.userTemplates()) }
        message("模板已保存")
    }

    fun deleteTemplate(id: String) {
        store.deleteUserTemplate(id)
        _state.update { it.copy(templates = assets.templates + store.userTemplates()) }
        message("模板已删除")
    }

    // ---------------- 生成 ----------------

    fun generate() {
        val s = _state.value
        val config = s.config
        if (!config.configured) {
            message("先到设置里粘贴 Colab 的配对信息")
            return
        }
        if (!s.imageReady) {
            message("当前是聊天模式，请先在设置中切换回生图")
            return
        }
        if (s.job is JobState.Submitting || s.job is JobState.Queued || s.job is JobState.Running) {
            message("还有任务在跑")
            return
        }
        val resolution = ModelResolver.resolve(
            ModelSelection(s.form.modelId, s.form.modelArtifact),
            s.info,
            s.presets,
            s.form.textEncoder,
            s.form.vae,
        )
        val resolved = when (resolution) {
            is ModelResolution.Ready -> resolution.model
            is ModelResolution.Error -> {
                message(resolution.message)
                return
            }
        }
        val preset = resolved.preset

        val positive = PromptBuilder.composePositive(s.form.positive, preset, s.form.autoQuality)
        if (positive.isBlank()) {
            message("先写点提示词")
            return
        }
        val negative = when {
            !preset.capabilities.negativePrompt -> ""
            s.form.autoNegative -> assets.negativePreset(preset.negativePreset)?.text.orEmpty()
            else -> s.form.negative
        }
        val fixedSeed = if (s.form.seedLocked) PromptBuilder.seedFromText(s.form.seedText) else null
        val seed = fixedSeed ?: PromptBuilder.randomSeed()
        val form = s.form.copy(seedText = seed.toString())

        val params = GenParams(
            positive = positive,
            negative = negative,
            steps = form.steps,
            cfg = form.cfg,
            sampler = form.sampler,
            scheduler = form.scheduler,
            width = form.width,
            height = form.height,
            batch = form.batch,
            seed = seed,
            lora = form.lora,
            loraStrength = form.loraStrength,
            denoise = preset.denoise,
        )

        _state.update { it.copy(form = form, job = JobState.Submitting(System.currentTimeMillis())) }
        store.saveForm(form)

        viewModelScope.launch {
            try {
                val graph = WorkflowRegistry.build(resolved, params)
                activeGraph = graph
                val pid = client.submit(
                    config.baseUrl,
                    config.token,
                    graph,
                    store.clientId,
                    resolved,
                    form.lora,
                    form.loraStrength,
                )
                jobPid = pid
                jobStartedAt = System.currentTimeMillis()
                jobCompleted = false
                _state.update { it.copy(job = JobState.Queued(pid, jobStartedAt)) }
                startTracking(pid)
            } catch (e: ApiException) {
                failJob(e.userMessage)
            } catch (e: Exception) {
                failJob(e.message ?: "提交失败")
            }
        }
    }

    private fun startTracking(pid: String) {
        jobTracker?.cancel()
        jobTracker = viewModelScope.launch {
            ws?.close(1000, null)
            ws = runCatching {
                client.openSocket(
                    _state.value.config.baseUrl,
                    _state.value.config.token,
                    store.clientId,
                    onEvent = { handleSocketEvent(pid, it) },
                    onClosed = { /* 轮询兜底，不处理 */ },
                )
            }.getOrNull()

            var failures = 0
            val deadline = System.currentTimeMillis() + 15 * 60 * 1000
            while (jobPid == pid && !jobCompleted && System.currentTimeMillis() < deadline) {
                delay(2000)
                try {
                    val queue = client.queue(_state.value.config.baseUrl, _state.value.config.token)
                    _state.update { it.copy(serverQueue = queue) }
                    val item = client.historyItem(_state.value.config.baseUrl, _state.value.config.token, pid)
                    if (item != null && item.images.isNotEmpty()) {
                        completeJob(pid, item)
                        failures = 0
                        break
                    }
                    failures = 0
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    failures++
                    if (failures >= 6) {
                        failJob("和 Colab 的连接断开了：${e.message ?: ""}")
                        break
                    }
                }
            }
            if (!jobCompleted && jobPid == pid) {
                failJob("生成超时（15 分钟），检查 Colab 会话是否还在跑")
            }
            closeSocket()
        }
    }

    private fun handleSocketEvent(pid: String, obj: JSONObject) {
        if (jobPid != pid || jobCompleted) return
        when (obj.optString("type")) {
            "execution_start" -> {
                val d = obj.optJSONObject("data")
                if (d != null && d.optString("prompt_id") != pid) return
                if (_state.value.job is JobState.Queued) {
                    _state.update { it.copy(job = JobState.Running(pid, 0, _state.value.form.steps, jobStartedAt)) }
                }
            }

            "executing" -> {
                val d = obj.optJSONObject("data") ?: return
                if (d.optString("prompt_id").isNotBlank() && d.optString("prompt_id") != pid) return
                val node = if (d.isNull("node")) null else d.optString("node").ifBlank { null }
                val current = _state.value.job
                if (current is JobState.Queued) {
                    _state.update { it.copy(job = JobState.Running(pid, 0, _state.value.form.steps, jobStartedAt, nodeLabel(node))) }
                } else if (current is JobState.Running) {
                    _state.update { it.copy(job = current.copy(node = nodeLabel(node))) }
                }
            }

            "progress" -> {
                val d = obj.optJSONObject("data") ?: return
                if (d.optString("prompt_id").isNotBlank() && d.optString("prompt_id") != pid) return
                val value = d.optInt("value", 0)
                val max = d.optInt("max", _state.value.form.steps)
                val current = _state.value.job
                _state.update {
                    it.copy(job = JobState.Running(pid, value, max.coerceAtLeast(1), jobStartedAt,
                        (current as? JobState.Running)?.node ?: "采样"))
                }
            }

            "execution_success" -> {
                val d = obj.optJSONObject("data")
                if (d != null && d.optString("prompt_id").isNotBlank() && d.optString("prompt_id") != pid) return
                // 历史轮询会拿到图片；这里兜底主动拉一次
                viewModelScope.launch {
                    val item = client.historyItem(_state.value.config.baseUrl, _state.value.config.token, pid)
                    if (item != null && item.images.isNotEmpty()) completeJob(pid, item)
                }
            }

            "execution_error" -> {
                val d = obj.optJSONObject("data")
                val text = d?.optString("exception_message").orEmpty().ifBlank { d?.optString("exception_type").orEmpty() }
                failJob("执行出错：${text.ifBlank { "未知错误" }}")
                jobCompleted = true
                closeSocket()
            }

            "status" -> {
                val queue = obj.optJSONObject("data")?.optJSONObject("status")?.optJSONObject("exec_info")
                if (queue != null) {
                    _state.update { it.copy(serverQueue = QueueStatus(0, queue.optInt("queue_remaining", 0))) }
                }
            }
        }
    }

    private fun completeJob(pid: String, item: HistoryItem) {
        if (jobCompleted) return
        jobCompleted = true
        val elapsed = System.currentTimeMillis() - jobStartedAt
        _state.update { it.copy(job = JobState.Success(pid, item, elapsed)) }
        closeSocket()
        refreshHistory()
        deliverResult(item)
    }

    /** 出图完成：按设置把图片自动下载到 App 私有存储 → 发系统通知（不自动进相册） */
    private fun deliverResult(item: HistoryItem) {
        val config = _state.value.config
        val autoDownload = _state.value.autoDownload
        viewModelScope.launch {
            var downloaded = 0
            if (config.configured && autoDownload) {
                item.images.forEach { ref ->
                    val local = LocalImageStore(getApplication()).exists(item.promptId, ref.filename)
                    if (local) {
                        downloaded++
                        return@forEach
                    }
                    val bytes = runCatching {
                        loader.bytes(ComfyClient.viewUrl(config.baseUrl, ref), config.token)
                    }.getOrNull()
                    if (bytes != null && localImages.write(item.promptId, ref.filename, bytes)) {
                        downloaded++
                    }
                }
            }
            Notifications.showGenerationDone(getApplication(), item.images.size, downloaded)
        }
    }

    private fun failJob(message: String, notify: Boolean = true) {
        _state.update { it.copy(job = JobState.Failed(message)) }
        if (notify) Notifications.showGenerationFailed(getApplication(), message)
    }

    private fun closeSocket() {
        ws?.close(1000, null)
        ws = null
    }

    fun cancelJob() {
        val s = _state.value
        val pid = jobPid
        jobCompleted = true
        jobTracker?.cancel()
        jobTracker = null
        closeSocket()
        _state.update { it.copy(job = JobState.Idle) }
        if (pid != null) {
            viewModelScope.launch {
                runCatching { client.interrupt(s.config.baseUrl, s.config.token) }
                runCatching { client.clearQueue(s.config.baseUrl, s.config.token) }
                message("已中断")
                delay(1500)
                runCatching { refreshHistory() }
            }
        }
    }

    fun dismissJob() {
        jobCompleted = true
        jobTracker?.cancel()
        jobTracker = null
        closeSocket()
        _state.update { it.copy(job = JobState.Idle) }
    }

    fun refreshHistory() {
        val config = _state.value.config
        if (!config.configured) return
        _state.update { it.copy(historyLoading = true, historyError = null) }
        viewModelScope.launch {
            try {
                val items = client.history(config.baseUrl, config.token, 60)
                _state.update { it.copy(history = items, historyLoading = false, historyError = null) }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                val detail = (e as? ApiException)?.userMessage ?: "历史加载失败，请检查网络后重试"
                _state.update {
                    it.copy(historyLoading = false, historyError = detail)
                }
            }
        }
    }

    // ---------------- 图片 ----------------

    fun openViewer(item: HistoryItem, ref: ImageRef? = null) {
        _state.update { it.copy(viewerItem = item, viewerRef = ref ?: item.firstImage) }
    }

    fun closeViewer() {
        _state.update { it.copy(viewerItem = null, viewerRef = null) }
    }

    fun reuseParams(item: HistoryItem) {
        val p = item.params ?: return
        val artifact = p.artifact.ifBlank { p.model }
        val state = _state.value
        val preset = state.presets.firstOrNull { it.id == p.profileId }
            ?: state.presets.firstOrNull { artifact.isNotBlank() && it.id != "generic" && it.matches(artifact) }
            ?: state.presets.firstOrNull { it.id == "generic" }
        if (preset == null || artifact.isBlank()) {
            message("历史记录缺少可识别的模型信息，未修改当前参数")
            return
        }
        val installed = state.availableModels.any {
            it.preset.id == preset.id && it.artifactName == artifact
        }
        updateForm {
            it.copy(
                modelId = preset.id,
                modelArtifact = artifact,
                textEncoder = p.textEncoder,
                vae = p.vae,
                positive = p.positive,
                negative = p.negative,
                steps = if (p.steps > 0) p.steps else it.steps,
                cfg = if (p.cfg > 0) p.cfg else it.cfg,
                sampler = p.sampler.ifBlank { it.sampler },
                scheduler = p.scheduler.ifBlank { it.scheduler },
                width = if (p.width > 0) p.width else it.width,
                height = if (p.height > 0) p.height else it.height,
                batch = if (p.batch > 0) p.batch else it.batch,
                seedText = p.seed.toString(),
                seedLocked = true,
                autoQuality = false,
                autoNegative = false,
                lora = p.lora,
                loraStrength = p.loraStrength,
            )
        }
        message(
            if (installed) "参数已填回生成页（种子已固定）"
            else "参数已填回，但原模型 $artifact 当前未安装，请安装后再生成",
        )
    }

    suspend fun loadImageBitmap(ref: ImageRef, targetW: Int, targetH: Int): android.graphics.Bitmap? {
        val config = _state.value.config
        if (!config.configured) return null
        return loader.load(ComfyClient.viewUrl(config.baseUrl, ref), config.token, targetW, targetH)
    }

    fun saveImage(item: HistoryItem, ref: ImageRef? = null) {
        val target = ref ?: item.firstImage ?: return
        val config = _state.value.config
        _state.update { it.copy(savingImage = true) }
        viewModelScope.launch {
            try {
                val bytes = localImages.read(item.promptId, target.filename)
                    ?: client.imageBytes(config.baseUrl, config.token, target)
                val uri = MediaSaver.savePng(getApplication(), bytes, target.filename)
                if (uri != null) message("已保存到相册（Pictures/AnimaColab）") else message("保存失败")
            } catch (e: Exception) {
                message("保存失败：${e.message ?: ""}")
            } finally {
                _state.update { it.copy(savingImage = false) }
            }
        }
    }

    fun shareImage(item: HistoryItem, ref: ImageRef? = null) {
        val target = ref ?: item.firstImage ?: return
        val config = _state.value.config
        _state.update { it.copy(savingImage = true) }
        viewModelScope.launch {
            try {
                val bytes = localImages.read(item.promptId, target.filename)
                    ?: client.imageBytes(config.baseUrl, config.token, target)
                val uri = MediaSaver.savePng(getApplication(), bytes, target.filename)
                if (uri != null) {
                    MediaSaver.share(getApplication(), uri)
                } else {
                    message("分享失败：无法写入相册")
                }
            } catch (e: Exception) {
                message("分享失败：${e.message ?: ""}")
            } finally {
                _state.update { it.copy(savingImage = false) }
            }
        }
    }

    // ---------------- 辅助 ----------------

    fun message(text: String) = _state.update { it.copy(message = text) }

    fun consumeMessage() = _state.update { it.copy(message = null) }

    fun serverSummary(): String {
        val s = _state.value
        val info = s.info ?: return "未连接"
        val device = info.device ?: s.connection.let { (it as? ConnectionState.Ready)?.health?.device }.orEmpty()
        val vram = info.vramTotalGb?.let { "%.1fG".format(Locale.US, it) }.orEmpty()
        return listOf(device, vram).filter { it.isNotBlank() }.joinToString(" · ")
            .ifBlank { s.colabAccelerator.shortLabel }
    }

    private fun nodeLabel(node: String?): String? {
        if (node == null) return null
        return when (activeGraph?.optJSONObject(node)?.optString("class_type")) {
            "CLIPLoader", "VAELoader", "UNETLoader", "CheckpointLoaderSimple" -> "加载模型"
            "CLIPTextEncode" -> "文本编码"
            "EmptyLatentImage", "EmptySD3LatentImage" -> "准备画布"
            "KSampler", "KSamplerAdvanced" -> "采样"
            "VAEDecode" -> "VAE 解码"
            "SaveImage" -> "保存图片"
            "LoraLoader", "LoraLoaderModelOnly" -> "加载 LoRA"
            else -> "执行节点"
        }
    }

    fun formatCreated(seconds: Long): String {
        if (seconds <= 0) return ""
        val date = if (seconds > 10_000_000_000L) Date(seconds) else Date(seconds * 1000)
        return SimpleDateFormat("MM-dd HH:mm", Locale.getDefault()).format(date)
    }

    fun elapsedText(startedAt: Long): String {
        val sec = ((System.currentTimeMillis() - startedAt) / 1000).coerceAtLeast(0)
        return if (sec < 60) "${sec}s" else "${sec / 60}m${sec % 60}s"
    }
}
