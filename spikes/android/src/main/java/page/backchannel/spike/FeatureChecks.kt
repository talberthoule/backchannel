package page.backchannel.spike

import android.content.Context
import com.google.mlkit.genai.common.ExperimentalGenAiApi
import com.google.mlkit.genai.common.FeatureStatus
import com.google.mlkit.genai.prompt.Feature
import com.google.mlkit.genai.prompt.GenerativeModel
import com.google.mlkit.genai.speechrecognition.SpeechRecognition
import com.google.mlkit.genai.speechrecognition.SpeechRecognizerOptions.Mode
import com.google.mlkit.genai.speechrecognition.speechRecognizerOptions
import com.google.mlkit.genai.summarization.Summarization
import com.google.mlkit.genai.summarization.SummarizerOptions
import java.io.File
import java.util.Locale
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject

// Feature availability depends on the task, configuration and provisioned models.
// Never download, start recognition, supply input or request a runtime permission.
private suspend fun feature(check: suspend () -> Int): String = try {
    when (withTimeoutOrNull(10000L) { check() }) {
        FeatureStatus.UNAVAILABLE -> "unavailable"
        FeatureStatus.DOWNLOADABLE -> "downloadable"
        FeatureStatus.DOWNLOADING -> "downloading"
        FeatureStatus.AVAILABLE -> "available"
        null -> "timeout"
        else -> "unknown"
    }
} catch (e: CancellationException) {
    throw e
} catch (_: TimeoutException) {
    "timeout"
} catch (_: Exception) {
    "error"
}

private suspend fun speechStatus(mode: Int) = feature {
    val options = speechRecognizerOptions {
        locale = Locale.US
        preferredMode = mode
    }
    SpeechRecognition.getClient(options).use { it.checkStatus() }
}

// Called from the probe's IO dispatcher. The summarizer uses a Java future.
private suspend fun summaryStatus(context: Context) = feature {
    val options = SummarizerOptions.builder(context)
        .setInputType(SummarizerOptions.InputType.CONVERSATION)
        .setOutputType(SummarizerOptions.OutputType.ONE_BULLET)
        .setLanguage(SummarizerOptions.Language.ENGLISH)
        .build()
    val client = Summarization.getClient(options)
    try {
        client.checkFeatureStatus().get(9, TimeUnit.SECONDS)
    } finally {
        client.close()
    }
}

@OptIn(ExperimentalGenAiApi::class)
private suspend fun structuredStatus(model: GenerativeModel) = feature {
    if (Feature.STRUCTURED_OUTPUT in model.getAvailableFeatures()) {
        FeatureStatus.AVAILABLE
    } else {
        FeatureStatus.UNAVAILABLE
    }
}

suspend fun recordFeatures(context: Context, model: GenerativeModel) {
    val results = JSONObject()
        .put("structured_output", structuredStatus(model))
        .put("speech_basic", speechStatus(Mode.MODE_BASIC))
        .put("speech_advanced", speechStatus(Mode.MODE_ADVANCED))
        .put("conversation_summary", summaryStatus(context))
    File(context.filesDir, "features.json").writeText(results.toString())
}
