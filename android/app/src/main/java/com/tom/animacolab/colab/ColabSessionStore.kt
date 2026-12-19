package com.tom.animacolab.colab

import android.content.Context
import com.tom.animacolab.data.Pairing

/** 一键模式持久化的 Colab 会话状态（App 重启后可复用） */
class ColabSessionStore(context: Context) {
    private val sp = context.getSharedPreferences("colab_session", Context.MODE_PRIVATE)

    var endpoint: String
        get() = sp.getString("endpoint", "").orEmpty()
        set(v) = sp.edit().putString("endpoint", v).apply()

    var kernelId: String
        get() = sp.getString("kernel_id", "").orEmpty()
        set(v) = sp.edit().putString("kernel_id", v).apply()

    var runtimeUrl: String
        get() = sp.getString("runtime_url", "").orEmpty()
        set(v) = sp.edit().putString("runtime_url", v).apply()

    var proxyToken: String
        get() = sp.getString("proxy_token", "").orEmpty()
        set(v) = sp.edit().putString("proxy_token", v).apply()

    var proxyExpiresAtMs: Long
        get() = sp.getLong("proxy_expires_at", 0L)
        set(v) = sp.edit().putLong("proxy_expires_at", v).apply()

    var pairUrl: String
        get() = sp.getString("pair_url", "").orEmpty()
        set(v) = sp.edit().putString("pair_url", v).apply()

    var pairToken: String
        get() = sp.getString("pair_token", "").orEmpty()
        set(v) = sp.edit().putString("pair_token", v).apply()

    var startedAtMs: Long
        get() = sp.getLong("started_at", 0L)
        set(v) = sp.edit().putLong("started_at", v).apply()

    /** 用户选择的加速卡（T4 / TPU v5e1），下次一键启动沿用。 */
    var accelerator: String
        get() = sp.getString("accelerator", ColabAccelerator.T4.id).orEmpty()
            .ifBlank { ColabAccelerator.T4.id }
        set(v) = sp.edit().putString("accelerator", v).apply()

    var modelIds: Set<String>
        get() = sp.getStringSet("model_ids", setOf("base"))?.toSet().orEmpty().ifEmpty { setOf("base") }
        set(value) = sp.edit().putStringSet("model_ids", value.toSet()).apply()

    var deploymentTarget: String
        get() = sp.getString("deployment_target", DeploymentTarget.Image.id).orEmpty()
            .ifBlank { DeploymentTarget.Image.id }
        set(value) = sp.edit().putString("deployment_target", value).apply()

    var activeDeploymentTarget: String
        get() = sp.getString("active_deployment_target", deploymentTarget).orEmpty()
            .ifBlank { deploymentTarget }
        set(value) = sp.edit().putString("active_deployment_target", value).apply()

    var chatModelId: String
        get() = sp.getString("chat_model_id", "qwen3.8-27b").orEmpty().ifBlank { "qwen3.8-27b" }
        set(value) = sp.edit().putString("chat_model_id", value).apply()

    val hasSession: Boolean get() = endpoint.isNotBlank()

    val hasPair: Boolean get() = pairUrl.isNotBlank() && pairToken.isNotBlank()

    fun existingPair(): Pairing.Pair? =
        if (hasPair) Pairing.Pair(pairUrl, pairToken) else null

    /** 清空会话状态，保留下次启动使用的加速卡、目标和模型选择。 */
    fun clear() {
        val selected = accelerator
        val models = modelIds
        val target = deploymentTarget
        val chatModel = chatModelId
        sp.edit().clear()
            .putString("accelerator", selected)
            .putStringSet("model_ids", models)
            .putString("deployment_target", target)
            .putString("chat_model_id", chatModel)
            .apply()
    }
}
