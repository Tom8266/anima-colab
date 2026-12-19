package com.tom.animacolab.data

import org.json.JSONArray
import org.json.JSONObject

interface WorkflowAdapter {
    val id: String
    fun build(model: ResolvedModel, params: GenParams): JSONObject
}

object WorkflowRegistry {
    private val adapters = listOf<WorkflowAdapter>(AnimaQwenWorkflow, MossImageWorkflow).associateBy { it.id }

    fun build(model: ResolvedModel, params: GenParams): JSONObject {
        val adapter = adapters[model.preset.workflowId]
            ?: throw IllegalArgumentException("暂不支持工作流 ${model.preset.workflowId}")
        return adapter.build(model, params)
    }
}

object MossImageWorkflow : WorkflowAdapter {
    override val id: String = "moss-image-v1"

    override fun build(model: ResolvedModel, params: GenParams): JSONObject {
        require(model.modelKind == "unet") { "MOSS-Image 工作流只支持 UNET 模型" }
        require(params.lora.isNullOrBlank()) { "MOSS-Image 工作流暂未启用 LoRA" }
        val p = params
        val g = JSONObject()
        g.put("1", JSONObject()
            .put("class_type", "CLIPLoader")
            .put("inputs", JSONObject()
                .put("clip_name", model.textEncoder)
                .put("type", "moss_image")
                .put("device", "default")))
        g.put("2", JSONObject()
            .put("class_type", "VAELoader")
            .put("inputs", JSONObject().put("vae_name", model.vae)))
        g.put("3", JSONObject()
            .put("class_type", "CLIPTextEncode")
            .put("inputs", JSONObject()
                .put("text", p.positive)
                .put("clip", JSONArray().put("1").put(0))))
        g.put("4", JSONObject()
            .put("class_type", "CLIPTextEncode")
            .put("inputs", JSONObject()
                .put("text", p.negative)
                .put("clip", JSONArray().put("1").put(0))))
        g.put("5", JSONObject()
            .put("class_type", "UNETLoader")
            .put("inputs", JSONObject()
                .put("unet_name", model.artifactName)
                .put("weight_dtype", "default")))
        g.put("6", JSONObject()
            .put("class_type", "EmptyFlux2LatentImage")
            .put("inputs", JSONObject()
                .put("width", p.width)
                .put("height", p.height)
                .put("batch_size", p.batch)))
        g.put("7", JSONObject()
            .put("class_type", "KSampler")
            .put("inputs", JSONObject()
                .put("seed", p.seed)
                .put("steps", p.steps)
                .put("cfg", p.cfg)
                .put("sampler_name", p.sampler)
                .put("scheduler", p.scheduler)
                .put("denoise", p.denoise)
                .put("model", JSONArray().put("10").put(0))
                .put("positive", JSONArray().put("3").put(0))
                .put("negative", JSONArray().put("4").put(0))
                .put("latent_image", JSONArray().put("6").put(0))))
        g.put("8", JSONObject()
            .put("class_type", "VAEDecode")
            .put("inputs", JSONObject()
                .put("samples", JSONArray().put("7").put(0))
                .put("vae", JSONArray().put("2").put(0))))
        g.put("9", JSONObject()
            .put("class_type", "SaveImage")
            .put("inputs", JSONObject()
                .put("filename_prefix", p.filenamePrefix)
                .put("images", JSONArray().put("8").put(0))))
        g.put("10", JSONObject()
            .put("class_type", "SkipLayerGuidanceDiTSimple")
            .put("inputs", JSONObject()
                .put("double_layers", "")
                .put("single_layers", "22")
                .put("start_percent", 0.0)
                .put("end_percent", 0.5)
                .put("model", JSONArray().put("5").put(0))))
        return g
    }
}

object AnimaQwenWorkflow : WorkflowAdapter {
    override val id: String = "anima-qwen-v1"

    override fun build(model: ResolvedModel, params: GenParams): JSONObject {
        require(model.modelKind == "unet") { "Anima Qwen 工作流只支持 UNET 模型" }
        val p = params
        val g = JSONObject()
        g.put("1", JSONObject()
            .put("class_type", "CLIPLoader")
            .put("inputs", JSONObject()
                .put("clip_name", model.textEncoder)
                .put("type", "stable_diffusion")
                .put("device", "default")))
        g.put("2", JSONObject()
            .put("class_type", "VAELoader")
            .put("inputs", JSONObject().put("vae_name", model.vae)))

        g.put("3", JSONObject()
            .put("class_type", "CLIPTextEncode")
            .put("inputs", JSONObject()
                .put("text", p.positive)
                .put("clip", JSONArray().put("1").put(0))))
        g.put("4", JSONObject()
            .put("class_type", "CLIPTextEncode")
            .put("inputs", JSONObject()
                .put("text", p.negative)
                .put("clip", JSONArray().put("1").put(0))))

        g.put("5", JSONObject()
            .put("class_type", "UNETLoader")
            .put("inputs", JSONObject()
                .put("unet_name", model.artifactName)
                .put("weight_dtype", "default")))

        val modelRef = if (!p.lora.isNullOrBlank()) {
            g.put("10", JSONObject()
                .put("class_type", "LoraLoaderModelOnly")
                .put("inputs", JSONObject()
                    .put("lora_name", p.lora)
                    .put("strength_model", p.loraStrength)
                    .put("model", JSONArray().put("5").put(0))))
            JSONArray().put("10").put(0)
        } else {
            JSONArray().put("5").put(0)
        }

        g.put("6", JSONObject()
            .put("class_type", "EmptyLatentImage")
            .put("inputs", JSONObject()
                .put("width", p.width)
                .put("height", p.height)
                .put("batch_size", p.batch)))

        g.put("7", JSONObject()
            .put("class_type", "KSampler")
            .put("inputs", JSONObject()
                .put("seed", p.seed)
                .put("steps", p.steps)
                .put("cfg", p.cfg)
                .put("sampler_name", p.sampler)
                .put("scheduler", p.scheduler)
                .put("denoise", p.denoise)
                .put("model", modelRef)
                .put("positive", JSONArray().put("3").put(0))
                .put("negative", JSONArray().put("4").put(0))
                .put("latent_image", JSONArray().put("6").put(0))))

        g.put("8", JSONObject()
            .put("class_type", "VAEDecode")
            .put("inputs", JSONObject()
                .put("samples", JSONArray().put("7").put(0))
                .put("vae", JSONArray().put("2").put(0))))
        g.put("9", JSONObject()
            .put("class_type", "SaveImage")
            .put("inputs", JSONObject()
                .put("filename_prefix", p.filenamePrefix)
                .put("images", JSONArray().put("8").put(0))))
        return g
    }
}
