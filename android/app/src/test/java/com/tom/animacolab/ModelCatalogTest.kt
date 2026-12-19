package com.tom.animacolab

import com.tom.animacolab.data.ModelCatalogParser
import com.tom.animacolab.data.ModelPreset
import com.tom.animacolab.data.ModelResolution
import com.tom.animacolab.data.ModelResolver
import com.tom.animacolab.data.ModelSelection
import com.tom.animacolab.data.QueueStatus
import com.tom.animacolab.data.ResolvedModel
import com.tom.animacolab.data.ServerInfo
import com.tom.animacolab.data.WorkflowRegistry
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.nio.file.Files
import java.nio.file.Path

class ModelCatalogTest {
    private val realPresets: List<ModelPreset> by lazy {
        ModelCatalogParser.parse(Files.readString(Path.of("src/main/assets/models.json")))
    }

    private fun server(
        unets: List<String> = listOf("anima-base-v1.0.safetensors"),
        textEncoders: List<String> = listOf("qwen_3_06b_base.safetensors"),
        vaes: List<String> = listOf("qwen_image_vae.safetensors"),
        checkpoints: List<String> = emptyList(),
    ) = ServerInfo(
        unets = unets,
        loras = emptyList(),
        vaes = vaes,
        textEncoders = textEncoders,
        samplers = listOf("er_sde", "euler"),
        schedulers = listOf("simple"),
        defaultUnet = unets.firstOrNull(),
        defaultVae = vaes.firstOrNull(),
        defaultTextEncoder = textEncoders.firstOrNull(),
        device = "Tesla T4",
        vramTotalGb = 14.6,
        queue = QueueStatus(0, 0),
        checkpoints = checkpoints,
    )

    @Test
    fun generatedCatalogPreservesExistingProfiles() {
        val presets = realPresets
        assertEquals(setOf("base", "aesthetic", "turbo", "kirazuri", "silvermoon", "2.9b", "moss-sft", "generic"), presets.map { it.id }.toSet())
        assertEquals("base", presets.single { it.recommended }.id)
        assertEquals(false, presets.first { it.id == "aesthetic" }.autoQuality)
        assertEquals("anima-qwen-v1", presets.first { it.id == "base" }.workflowId)
        assertEquals(listOf("base", "moss-sft"), presets.filter { it.downloadable }.map { it.id })
    }

    @Test
    fun mossWorkflowUsesOfficialLatentAndNegativeSkipLayer() {
        val preset = realPresets.single { it.id == "moss-sft" }
        val model = ResolvedModel(
            preset,
            preset.modelFile,
            "unet",
            "qwen3.5_9b_w4a8_gptq.safetensors",
            "flux2-vae_small.safetensors",
        )
        val graph = WorkflowRegistry.build(model, GenParamsForTest.value)
        assertEquals("moss_image", graph.getJSONObject("1").getJSONObject("inputs").getString("type"))
        assertEquals("EmptyFlux2LatentImage", graph.getJSONObject("6").getString("class_type"))
        val slg = graph.getJSONObject("10")
        assertEquals("SkipLayerGuidanceDiTSimple", slg.getString("class_type"))
        assertEquals("22", slg.getJSONObject("inputs").getString("single_layers"))
        assertEquals(0.5, slg.getJSONObject("inputs").getDouble("end_percent"), 0.0001)
        assertEquals(listOf("10", 0), graph.getJSONObject("7").getJSONObject("inputs").getJSONArray("model").let {
            listOf(it.getString(0), it.getInt(1))
        })
    }

    @Test
    fun chatCatalogParsesIndependentRuntimeAndDefaults() {
        val raw = Files.readString(Path.of("src/main/assets/models.json"))
        val models = ModelCatalogParser.parseChatModels(raw)
        val qwen = models.single { it.id == "qwen3.8-27b" }
        assertEquals("llama_cpp", qwen.runtime)
        assertEquals(4096, qwen.context)
        assertEquals(1024, qwen.maxOutput)
        assertEquals(listOf("t4"), qwen.accelerators)
        assertEquals(13146393504L, qwen.artifacts.single().minBytes)
        assertTrue(qwen.downloadable)
    }

    @Test
    fun availableKeepsEveryArtifactAndUnknownModel() {
        val models = ModelResolver.available(
            server(unets = listOf(
                "anima-base-v1.0.safetensors",
                "anima-base-community.safetensors",
                "anima-aesthetic-v1.1.safetensors",
                "unknown.safetensors",
            )),
            realPresets,
        )
        assertEquals(4, models.size)
        assertEquals(2, models.count { it.preset.id == "base" })
        assertEquals("unknown.safetensors", models.single { it.preset.id == "generic" }.artifactName)
    }

    @Test
    fun exactFilenameWinsOverEarlierAlias() {
        val base = realPresets.first { it.id == "base" }
        val broad = base.copy(id = "broad", modelFile = "", recommended = false)
        val models = ModelResolver.available(server(), listOf(broad, base))
        assertEquals("base", models.single().preset.id)
    }

    @Test
    fun legacySelectionPrefersExactCatalogArtifact() {
        val result = ModelResolver.resolve(
            ModelSelection("base", ""),
            server(unets = listOf("anima-base-community.safetensors", "anima-base-v1.0.safetensors")),
            realPresets,
        )
        val model = (result as ModelResolution.Ready).model
        assertEquals("anima-base-v1.0.safetensors", model.artifactName)
    }

    @Test
    fun removedSelectionDoesNotFallBack() {
        val result = ModelResolver.resolve(ModelSelection("base", "removed.safetensors"), server(), realPresets)
        assertTrue(result is ModelResolution.Error)
        assertTrue((result as ModelResolution.Error).message.contains("重新选择"))
    }

    @Test
    fun missingDependencyIsExplicit() {
        val result = ModelResolver.resolve(
            ModelSelection("base", "anima-base-v1.0.safetensors"),
            server(vaes = emptyList()),
            realPresets,
        )
        assertTrue(result is ModelResolution.Error)
        assertTrue((result as ModelResolution.Error).message.contains("qwen_image_vae"))
    }

    @Test
    fun checkpointNeedsDedicatedWorkflow() {
        val result = ModelResolver.resolve(
            ModelSelection("generic", "model.ckpt"),
            server(unets = emptyList(), checkpoints = listOf("model.ckpt")),
            realPresets,
        )
        assertTrue(result is ModelResolution.Error)
        assertTrue((result as ModelResolution.Error).message.contains("暂不支持"))
    }

    @Test
    fun historyCanRestoreExactDependencies() {
        val result = ModelResolver.resolve(
            ModelSelection("base", "anima-base-v1.0.safetensors"),
            server(textEncoders = listOf("qwen_3_06b_base.safetensors", "custom-te.safetensors"), vaes = listOf("qwen_image_vae.safetensors", "custom-vae.safetensors")),
            realPresets,
            textEncoderOverride = "custom-te.safetensors",
            vaeOverride = "custom-vae.safetensors",
        )
        val model = (result as ModelResolution.Ready).model
        assertEquals("custom-te.safetensors", model.textEncoder)
        assertEquals("custom-vae.safetensors", model.vae)
    }

    @Test(expected = IllegalArgumentException::class)
    fun unknownWorkflowFailsInsteadOfUsingAnimaGraph() {
        val preset = realPresets.first { it.id == "base" }.copy(workflowId = "future-workflow")
        WorkflowRegistry.build(
            ResolvedModel(preset, "anima-base-v1.0.safetensors", "unet", "te.safetensors", "vae.safetensors"),
            GenParamsForTest.value,
        )
    }

    @Test(expected = IllegalArgumentException::class)
    fun duplicateIdsAreRejected() {
        val raw = Files.readString(Path.of("src/main/assets/models.json"))
        val duplicate = raw.replaceFirst("\"id\": \"aesthetic\"", "\"id\": \"base\"")
        ModelCatalogParser.parse(duplicate)
    }
}

private object GenParamsForTest {
    val value = com.tom.animacolab.data.GenParams(
        positive = "safe",
        negative = "",
        steps = 30,
        cfg = 4.5,
        sampler = "er_sde",
        scheduler = "simple",
        width = 1024,
        height = 1024,
        batch = 1,
        seed = 1,
    )
}
