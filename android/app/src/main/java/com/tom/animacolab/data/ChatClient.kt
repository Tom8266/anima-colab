package com.tom.animacolab.data

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.io.InputStreamReader
import java.util.UUID
import java.util.concurrent.TimeUnit

data class ChatMessage(
    val id: String = UUID.randomUUID().toString(),
    val role: String,
    val content: String,
    val createdAt: Long = System.currentTimeMillis(),
)

internal class SseDecoder {
    private var pending = ""
    private val data = StringBuilder()
    private val events = mutableListOf<String>()

    fun feed(chunk: String): List<String> {
        pending += chunk
        while (true) {
            val index = pending.indexOf('\n')
            if (index < 0) break
            val line = pending.substring(0, index).removeSuffix("\r")
            pending = pending.substring(index + 1)
            processLine(line)
        }
        return drain()
    }

    fun finish(): List<String> {
        if (pending.isNotEmpty()) {
            processLine(pending.removeSuffix("\r"))
            pending = ""
        }
        processLine("")
        return drain()
    }

    private fun processLine(line: String) {
        if (line.isEmpty()) {
            if (data.isNotEmpty()) {
                events += data.toString()
                data.setLength(0)
            }
            return
        }
        if (line.startsWith("data:")) {
            if (data.isNotEmpty()) data.append('\n')
            data.append(line.substring(5).removePrefix(" "))
        }
    }

    private fun drain(): List<String> {
        if (events.isEmpty()) return emptyList()
        val result = events.toList()
        events.clear()
        return result
    }
}

class ChatClient {
    private val http: OkHttpClient = OkHttpClient.Builder()
        .proxySelector(LoopbackBypassProxySelector())
        .connectTimeout(20, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.SECONDS)
        .writeTimeout(60, TimeUnit.SECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()

    suspend fun stream(
        config: Config,
        messages: List<ChatMessage>,
        preset: ChatModelPreset,
        onReasoning: () -> Unit,
        onDelta: (String) -> Unit,
    ) = withContext(Dispatchers.IO) {
        suspendCancellableCoroutine { continuation ->
            val jsonMessages = JSONArray()
            messages.forEach { message ->
                jsonMessages.put(JSONObject()
                    .put("role", message.role)
                    .put("content", message.content))
            }
            val body = JSONObject()
                .put("model", preset.id)
                .put("messages", jsonMessages)
                .put("stream", true)
                .put("max_tokens", preset.maxOutput)
                .put("temperature", preset.temperature)
                .put("top_p", preset.topP)
                .put("top_k", preset.topK)
                .put("min_p", preset.minP)
                .toString()
            val request = Request.Builder()
                .url(config.baseUrl.trimEnd('/') + "/anima/v1/chat/completions")
                .header("Authorization", "Bearer ${config.token}")
                .header("Accept", "text/event-stream")
                .post(body.toRequestBody("application/json; charset=utf-8".toMediaType()))
                .build()
            val call = http.newCall(request)
            continuation.invokeOnCancellation { call.cancel() }
            try {
                call.execute().use { response ->
                    if (!response.isSuccessful) {
                        throw ApiException(chatError(response.code, response.body?.string().orEmpty()))
                    }
                    val responseBody = response.body ?: throw ApiException("聊天服务返回了空响应")
                    val decoder = SseDecoder()
                    var completed = false
                    InputStreamReader(responseBody.byteStream(), Charsets.UTF_8).use { reader ->
                        val chars = CharArray(4096)
                        while (!completed) {
                            val count = reader.read(chars)
                            if (count < 0) break
                            decoder.feed(String(chars, 0, count)).forEach { event ->
                                completed = consumeEvent(event, onReasoning, onDelta)
                            }
                        }
                        if (!completed) {
                            decoder.finish().forEach { event ->
                                completed = consumeEvent(event, onReasoning, onDelta)
                            }
                        }
                    }
                }
                continuation.resume(Unit)
            } catch (e: CancellationException) {
                continuation.resumeWithException(e)
            } catch (e: IOException) {
                continuation.resumeWithException(ApiException("聊天连接中断，请检查 Colab 状态后重试", e))
            } catch (e: Exception) {
                continuation.resumeWithException(e)
            }
        }
    }

    private fun consumeEvent(
        event: String,
        onReasoning: () -> Unit,
        onDelta: (String) -> Unit,
    ): Boolean {
        if (event.trim() == "[DONE]") return true
        val payload = runCatching { JSONObject(event) }.getOrNull() ?: return false
        val error = payload.optJSONObject("error")
        if (error != null) {
            throw ApiException(error.optString("message").ifBlank { "聊天服务返回错误" })
        }
        val delta = payload.optJSONArray("choices")
            ?.optJSONObject(0)
            ?.optJSONObject("delta")
        if (delta != null) {
            val reasoning = delta.optString("reasoning_content")
            if (reasoning.isNotEmpty()) onReasoning()
            val content = delta.optString("content")
            if (content.isNotEmpty()) onDelta(content)
        }
        return false
    }

    private fun chatError(code: Int, text: String): String {
        val detail = runCatching {
            val payload = JSONObject(text)
            payload.optString("error").ifBlank {
                payload.optJSONObject("error")?.optString("message").orEmpty()
            }
        }.getOrDefault("")
        val hint = when (code) {
            400 -> "聊天请求超出当前上下文或格式不受支持"
            401 -> "配对 token 已失效，请重新连接 Colab"
            404 -> "聊天接口不存在，请重新部署服务端"
            502 -> "Qwen 聊天服务未就绪或已中断"
            else -> "聊天请求失败 HTTP $code"
        }
        return if (detail.isBlank()) hint else "$hint（$detail）"
    }
}
