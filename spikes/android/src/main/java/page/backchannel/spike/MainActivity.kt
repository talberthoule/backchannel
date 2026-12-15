package page.backchannel.spike

import android.Manifest.permission.*
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.media.projection.MediaProjectionManager
import android.os.*
import android.view.View
import android.widget.*
import kotlinx.coroutines.*
import java.io.File
import java.nio.file.Files

class MainActivity : Activity() {
    private val scope = MainScope()
    private val results by lazy { getSharedPreferences("results", MODE_PRIVATE) }
    private lateinit var status: TextView
    private lateinit var list: LinearLayout
    private var target: String? = null
    // Rotation cancels the old scope, but an IO write can still be unwinding.
    // All activity instances check the same job until that work has finished.
    private companion object {
        var nanoJob: Job? = null
    }

    private fun writing() = Playback.busy || nanoJob?.isCompleted == false

    override fun onCreate(saved: Bundle?) {
        super.onCreate(saved)
        target = saved?.getString("target")
        list = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(24), dp(20), dp(24))
            setOnApplyWindowInsetsListener { view, insets ->
                view.setPadding(dp(20), insets.systemWindowInsetTop + dp(24),
                    dp(20), insets.systemWindowInsetBottom + dp(24))
                insets
            }
        }
        setContentView(ScrollView(this).apply {
            setBackgroundColor(Color.rgb(249, 251, 250))
            addView(list)
        })
        text("Backchannel probes", 25)
        text("${Build.MODEL}  /  Android ${Build.VERSION.RELEASE}  /  API ${Build.VERSION.SDK_INT}")
        status = text("", 16).apply {
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
            typeface = Typeface.MONOSPACE
        }
        text("Playback capture", 19)
        text("Captures playback for 8 seconds after Android asks permission. No microphone or video. Each run replaces the private WAV. Get everyone's permission before a call test.")
        button("Record test tone") { consent("tone") }
        button("Test blocked audio") { consent("blocked") }
        for ((pkg, name) in PLAYBACK_APPS) {
            val info = runCatching { packageManager.getPackageInfo(pkg, 0) }.getOrNull() ?: continue
            button("Record $name ${info.versionName}") { consent(pkg) }
        }
        button("Stop capture") { stopService(Intent(this, Playback::class.java)) }
        text("Gemini Nano", 19)
        text("Checks the local Prompt API and tests three fictional conversations. No model download or cloud fallback.")
        button("Test Nano") { probe(false) }
        if ((1..3).all { File(filesDir, "$it.txt").isFile }) {
            button("Test three private transcripts") { probe(true) }
        }
        button("Erase local probe data") {
            if (writing()) {
                results.edit().putString("status", "Probe busy. Retry erasure when it stops.").apply()
            } else {
                eraseProbeData()
            }
        }
    }

    private fun eraseProbeData() {
        var complete = true
        // Try every known path even when one is locked. Never follow a directory
        // recursively or include a name, transcript or exception in the status.
        for (name in listOf("probe.wav", "nano.jsonl", "features.json", "1.txt", "2.txt", "3.txt")) {
            try {
                Files.deleteIfExists(File(filesDir, name).toPath())
            } catch (_: Exception) {
                complete = false
            }
        }
        if (results.edit().clear().commit() && complete) {
            recreate()
        } else {
            results.edit().putString("status", "Erase incomplete. Retry or clear app storage.").apply()
        }
    }

    private fun dp(value: Int) = (value * resources.displayMetrics.density).toInt()
    private fun text(label: String, size: Int = 15) = TextView(this).apply {
        text = label
        textSize = size.toFloat()
        setTextColor(Color.rgb(16, 28, 27))
        if (size > 16) setTypeface(null, Typeface.BOLD)
        setPadding(0, dp(8), 0, dp(8))
        list.addView(this)
    }

    private fun button(label: String, action: () -> Unit) {
        list.addView(Button(this).apply {
            text = label
            isAllCaps = false
            minHeight = dp(52)
            setTextColor(Color.WHITE)
            backgroundTintList = android.content.res.ColorStateList.valueOf(Color.rgb(15, 118, 110))
            setOnClickListener { action() }
        })
    }

    private val refresh = object : Runnable {
        override fun run() {
            val message = results.getString("status", "Ready")
            if (status.text != message) status.text = message
            status.postDelayed(this, 400)
        }
    }

    override fun onResume() { super.onResume(); refresh.run() }
    override fun onPause() { status.removeCallbacks(refresh); super.onPause() }
    override fun onDestroy() { scope.cancel(); super.onDestroy() }
    override fun onSaveInstanceState(out: Bundle) {
        out.putString("target", target)
        super.onSaveInstanceState(out)
    }

    private fun consent(mode: String) {
        if (writing()) return
        target = mode
        val needed = mutableListOf(RECORD_AUDIO)
        if (Build.VERSION.SDK_INT >= 33) needed += POST_NOTIFICATIONS
        val missing = needed.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (missing.isNotEmpty()) requestPermissions(missing.toTypedArray(), 1)
        else startActivityForResult(getSystemService(MediaProjectionManager::class.java).createScreenCaptureIntent(), 2)
    }

    override fun onRequestPermissionsResult(code: Int, names: Array<out String>, grants: IntArray) {
        super.onRequestPermissionsResult(code, names, grants)
        if (code != 1) return
        if (grants.isNotEmpty() && grants.all { it == PackageManager.PERMISSION_GRANTED }) {
            target?.let { consent(it) }
        } else results.edit().putString("status", "Permission declined").apply()
    }

    override fun onActivityResult(code: Int, result: Int, data: Intent?) {
        super.onActivityResult(code, result, data)
        if (code != 2) return
        val mode = target ?: return
        target = null
        if (result != RESULT_OK || data == null) {
            results.edit().putString("status", "Capture cancelled").apply()
            return
        }
        startForegroundService(Intent(this, Playback::class.java)
            .putExtra("consent", data).putExtra("target", mode))
    }

    private fun probe(real: Boolean) {
        if (writing()) return
        results.edit().putString("status", "Checking Nano availability").apply()
        nanoJob = scope.launch {
            val report = withContext(Dispatchers.IO) { nanoProbe(applicationContext, real) }
            results.edit().putString("status", report).apply()
        }
    }
}

val PLAYBACK_APPS = mapOf(
    "page.backchannel.tone" to "test player",
    "com.microsoft.teams" to "Teams", "com.google.android.apps.tachyon" to "Meet",
    "com.google.android.apps.meetings" to "Meet original", "us.zoom.videomeetings" to "Zoom"
)
