package com.tom.animacolab

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.tom.animacolab.data.ApiException
import com.tom.animacolab.data.ChatClient
import com.tom.animacolab.data.ChatMessage
import com.tom.animacolab.data.ChatModelPreset
import com.tom.animacolab.data.ChatStore
import com.tom.animacolab.data.Config
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

internal fun trimChatHistory(messages: List<ChatMessage>, maxChars: Int): List<ChatMessage> {
    val result = mutableListOf<ChatMessage>()
    var used = 0
    for (message in messages.filter { it.content.isNotBlank() }.asReversed()) {
        val cost = message.content.length + 16
        if (used + cost > maxChars) {
            if (result.isEmpty()) {
                result += message.copy(content = message.content.takeLast((maxChars - 16).coerceAtLeast(1)))
            }
            break
        }
        result += message
        used += cost
    }
    return result.asReversed().dropWhile { it.role != "user" }
}

data class ChatUiState(
    val messages: List<ChatMessage> = emptyList(),
    val input: String = "",
    val sending: Boolean = false,
    val thinking: Boolean = false,
    val error: String? = null,
)

class ChatViewModel(app: Application) : AndroidViewModel(app) {
    private val client = ChatClient()
    private val store = ChatStore(app)
    private val activity = (app as AnimaApplication).chatBusy
    private val _state = MutableStateFlow(ChatUiState(messages = store.load()))
    val state: StateFlow<ChatUiState> = _state.asStateFlow()
    private var chatJob: Job? = null

    fun setInput(value: String) {
        _state.update { it.copy(input = value.take(4000)) }
    }

    fun send(config: Config, preset: ChatModelPreset, serviceReady: Boolean) {
        val prompt = _state.value.input.trim()
        if (prompt.isEmpty() || _state.value.sending) return
        val history = if (_state.value.error != null &&
            _state.value.messages.lastOrNull()?.role == "assistant"
        ) {
            _state.value.messages.dropLast(1)
        } else {
            _state.value.messages
        }
        val user = ChatMessage(role = "user", content = prompt)
        _state.update { it.copy(input = "") }
        beginStream(config, preset, serviceReady, history + user)
    }

    fun retry(config: Config, preset: ChatModelPreset, serviceReady: Boolean) {
        val messages = _state.value.messages
        if (_state.value.sending || messages.lastOrNull()?.role != "assistant") return
        beginStream(config, preset, serviceReady, messages.dropLast(1))
    }

    fun stop() {
        chatJob?.cancel()
    }

    fun clear() {
        chatJob?.cancel()
        activity.value = false
        store.clear()
        _state.value = ChatUiState()
    }

    private fun beginStream(
        config: Config,
        preset: ChatModelPreset,
        serviceReady: Boolean,
        history: List<ChatMessage>,
    ) {
        if (_state.value.sending) return
        if (!config.configured || !serviceReady) {
            _state.update { it.copy(error = "请先部署并连接 Qwen 聊天服务") }
            return
        }
        if (history.lastOrNull()?.role != "user") {
            _state.update { it.copy(error = "没有可发送的消息") }
            return
        }
        val assistant = ChatMessage(role = "assistant", content = "")
        activity.value = true
        _state.update {
            it.copy(messages = history + assistant, sending = true, thinking = true, error = null)
        }
        store.save(_state.value.messages)
        val maxChars = (preset.context - preset.maxOutput - 256).coerceAtLeast(512) * 2
        val requestMessages = trimChatHistory(history, maxChars)
        chatJob = viewModelScope.launch {
            try {
                client.stream(
                    config = config,
                    messages = requestMessages,
                    preset = preset,
                    onReasoning = { _state.update { it.copy(thinking = true) } },
                    onDelta = { delta ->
                        _state.update { current ->
                            current.copy(
                                thinking = false,
                                messages = current.messages.map { message ->
                                    if (message.id == assistant.id) {
                                        message.copy(content = message.content + delta)
                                    } else {
                                        message
                                    }
                                },
                            )
                        }
                    },
                )
                val empty = _state.value.messages.firstOrNull { it.id == assistant.id }?.content.isNullOrBlank()
                if (empty) throw ApiException("聊天服务没有返回正文，请重试")
                finish(null)
            } catch (e: CancellationException) {
                finish(null)
                throw e
            } catch (e: Exception) {
                finish(e.message ?: "聊天失败，请重试")
            } finally {
                chatJob = null
            }
        }
    }

    private fun finish(error: String?) {
        activity.value = false
        _state.update { current ->
            current.copy(sending = false, thinking = false, error = error)
        }
        store.save(_state.value.messages)
    }
}
