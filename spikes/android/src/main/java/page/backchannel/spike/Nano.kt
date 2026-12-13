package page.backchannel.spike

import android.content.Context
import android.os.SystemClock
import com.google.mlkit.genai.common.FeatureStatus
import com.google.mlkit.genai.prompt.Generation
import com.google.mlkit.genai.prompt.GenerativeModel
import com.google.mlkit.genai.prompt.TextPart
import com.google.mlkit.genai.prompt.generateContentRequest
import java.io.File
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject

private fun synthetic(index: Int): String {
    val ending = listOf("We cannot afford that price.", "Our deadline rules that out.", "Thanks for the update.")
    return "S1: We reviewed the project plan.\nS2: I saw the notes.\n".repeat(1400) +
        "S1: We propose the pilot next month for forty thousand.\nS2: " + ending[index - 1]
}

private data class ResponseCheck(val count: Int, val buyerAttributed: Boolean)

private fun validItems(body: String): ResponseCheck? = runCatching {
    val items = JSONObject(body).getJSONArray("items")
    require(items.length() <= 2)
    for (i in 0 until items.length()) {
        val item = items.getJSONObject(i)
        require(item.getString("item_type") == "objection")
        require(item.getString("severity") in setOf("low", "medium", "high"))
        require(item.has("speaker_id") && (item.isNull("speaker_id") ||
            item.getString("speaker_id") in setOf("S1", "S2")))
        for (name in listOf("question", "response_now", "bigger_picture", "source_context")) {
            require((item.get(name) as String).isNotBlank())
        }
    }
    ResponseCheck(items.length(), items.length() == 1 && items.getJSONObject(0).optString("speaker_id") == "S2")
}.getOrNull()

suspend fun nanoProbe(context: Context, real: Boolean): String {
    val report = File(context.filesDir, "nano.jsonl")
    report.delete()
    try {
        if (!real) recordFeatures(context)
        val model = Generation.getClient()
        try {
            when (withTimeoutOrNull(30000L) { model.checkStatus() }) {
                FeatureStatus.UNAVAILABLE -> return "Nano unavailable"
                FeatureStatus.DOWNLOADABLE -> return "Nano requires download"
                FeatureStatus.DOWNLOADING -> return "Nano downloading"
                FeatureStatus.AVAILABLE -> Unit
                else -> return "Nano status unknown"
            }
            return sweep(context, real, model, report)
        } finally {
            model.close()
        }
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        return "Nano error · ${e.javaClass.simpleName}"
    }
}

private suspend fun sweep(context: Context, real: Boolean, model: GenerativeModel, report: File): String {
    val baseModel = try {
        withTimeoutOrNull(10000L) { model.getBaseModelName() }
    } catch (e: CancellationException) {
        throw e
    } catch (_: Exception) {
        null // Model identification is optional on older AICore versions.
    }
    val template = context.assets.open("objection.prompt").bufferedReader().use { it.readText() }
    var total = 0
    var valid = 0
    for (index in 1..3) {
        val input = if (real) {
            val file = File(context.filesDir, "$index.txt")
            require(file.length() in 1L..2_000_000L)
            file.readText()
        } else synthetic(index)
        for (size in listOf(512, 2048, 4096, 8192, 16384, 32768, 65536)) {
            val fragment = input.takeLast(size)
            val row = JSONObject().put("fixture", index).put("private", real).put("chars", fragment.length)
            row.put("base_model", baseModel ?: JSONObject.NULL)
            total++
            val ok = measure(model, template, fragment, row, index, real)
            if (ok) valid++
            report.appendText(row.toString() + "\n")
            if (!ok || size >= input.length) break
        }
    }
    return "Nano finished · $valid of $total schema valid"
}

private suspend fun measure(
    model: GenerativeModel, template: String, fragment: String, row: JSONObject, index: Int, real: Boolean
): Boolean {
    val request = generateContentRequest(TextPart(template.replace("__TRANSCRIPT__", fragment))) {
        temperature = 0.2f
        candidateCount = 1
    }
    return try {
        val tokens = withTimeoutOrNull(10000L) { model.countTokens(request).totalTokens }
        row.put("input_tokens", tokens ?: JSONObject.NULL)
        val start = SystemClock.elapsedRealtime()
        val output = withTimeoutOrNull(60000L) { model.generateContent(request) }
        row.put("generation_ms", SystemClock.elapsedRealtime() - start)
        val check = output?.candidates?.firstOrNull()?.text?.let(::validItems)
        row.put("schema_valid", check != null)
        row.put("timed_out", output == null)
        if (check != null) {
            row.put("items", check.count)
            if (!real) {
                row.put("expected_detection", (check.count > 0) == (index != 3))
                if (index != 3) row.put("buyer_attributed", check.buyerAttributed)
            }
        }
        check != null
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        row.put("error_type", e.javaClass.simpleName)
        false
    }
}
