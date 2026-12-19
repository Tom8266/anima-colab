package com.tom.animacolab.colab

enum class DeploymentTarget(val id: String, val label: String) {
    Image("image", "生图"),
    Chat("chat", "AI 聊天"),
    ;

    companion object {
        fun fromId(id: String): DeploymentTarget = entries.firstOrNull { it.id == id } ?: Image
    }
}
