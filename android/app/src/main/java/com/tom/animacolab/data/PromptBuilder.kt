package com.tom.animacolab.data

object PromptBuilder {
    fun composePositive(userPrompt: String, preset: ModelPreset?, autoQuality: Boolean): String {
        val prompt = userPrompt.trim()
        if (!autoQuality) return prompt
        val quality = preset?.qualityPositive?.trim().orEmpty()
        if (quality.isBlank()) return prompt
        if (prompt.isBlank()) return quality
        val low = prompt.lowercase()
        val has = quality.split(',').any { part ->
            val t = part.trim().lowercase()
            t.isNotBlank() && low.contains(t)
        }
        return if (has) prompt else "$quality, $prompt"
    }

    fun sizeLabel(w: Int, h: Int): String = "${w}×${h}"

    fun seedFromText(text: String): Long? =
        text.trim().takeIf { it.isNotEmpty() }?.toLongOrNull()?.coerceIn(0L, 4294967295L)

    fun randomSeed(): Long = System.currentTimeMillis() % 4294967295L
}
