package com.tom.animacolab.data

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject

class ChatStore(context: Context) {
    private val sp = context.getSharedPreferences("anima_chat", Context.MODE_PRIVATE)

    fun load(): List<ChatMessage> {
        val raw = sp.getString("messages", "[]").orEmpty()
        val array = runCatching { JSONArray(raw) }.getOrNull() ?: return emptyList()
        return (0 until array.length()).mapNotNull { index ->
            val item = array.optJSONObject(index) ?: return@mapNotNull null
            val role = item.optString("role")
            val content = item.optString("content")
            if (role !in setOf("user", "assistant") || content.isBlank()) {
                return@mapNotNull null
            }
            ChatMessage(
                id = item.optString("id").ifBlank { "restored-$index" },
                role = role,
                content = content,
                createdAt = item.optLong("createdAt", index.toLong()),
            )
        }.takeLast(MAX_MESSAGES)
    }

    fun save(messages: List<ChatMessage>) {
        val array = JSONArray()
        messages.filter { it.content.isNotBlank() }.takeLast(MAX_MESSAGES).forEach { message ->
            array.put(JSONObject()
                .put("id", message.id)
                .put("role", message.role)
                .put("content", message.content)
                .put("createdAt", message.createdAt))
        }
        sp.edit().putString("messages", array.toString()).apply()
    }

    fun clear() {
        sp.edit().remove("messages").apply()
    }

    private companion object {
        const val MAX_MESSAGES = 100
    }
}
