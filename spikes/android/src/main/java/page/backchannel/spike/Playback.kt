package page.backchannel.spike

import android.app.*
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.*
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.*
import java.io.File
import java.nio.file.Files
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.*

private const val RATE = 48000
private const val SECONDS = 8

class Playback : Service() {
    companion object { @Volatile var busy = false }
    @Volatile private var cancelled = false
    private var projection: MediaProjection? = null

    override fun onBind(intent: Intent?) = null

    private fun status(message: String) {
        getSharedPreferences("results", MODE_PRIVATE).edit().putString("status", message).apply()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == "stop") {
            stopSelf()
            return START_NOT_STICKY
        }
        if (busy) return START_NOT_STICKY
        busy = true
        try {
            val target = requireNotNull(intent?.getStringExtra("target"))
            val permission = requireNotNull(intent?.getParcelableExtra<Intent>("consent"))
            val uid = when (target) {
                "tone", "blocked" -> applicationInfo.uid
                in PLAYBACK_APPS -> packageManager.getApplicationInfo(target, 0).uid
                else -> error("Unsupported source")
            }
            showNotification()
            val manager = getSystemService(MediaProjectionManager::class.java)
            val session = requireNotNull(manager.getMediaProjection(Activity.RESULT_OK, permission))
            projection = session
            session.registerCallback(object : MediaProjection.Callback() {
                override fun onStop() { cancelled = true }
            }, Handler(mainLooper))
            status("Capturing $target")
            Thread {
                try {
                    capture(session, target, uid)
                } catch (e: Exception) {
                    status("Capture failed · ${e.javaClass.simpleName}")
                } finally {
                    busy = false
                    stopSelf()
                }
            }.start()
        } catch (e: Exception) {
            busy = false
            status("Capture unavailable · ${e.javaClass.simpleName}")
            stopSelf()
        }
        return START_NOT_STICKY
    }

    private fun showNotification() {
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel("playback", "Playback probe", NotificationManager.IMPORTANCE_LOW))
        val stop = PendingIntent.getService(this, 0, Intent(this, Playback::class.java).setAction("stop"),
            PendingIntent.FLAG_IMMUTABLE)
        val notice = Notification.Builder(this, "playback")
            .setSmallIcon(android.R.drawable.ic_media_play)
            .setContentTitle("Backchannel is recording playback")
            .setContentText("Stops after 8 seconds")
            .setOngoing(true)
            .addAction(Notification.Action.Builder(null, "Stop", stop).build())
            .build()
        startForeground(1, notice, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
    }

    override fun onDestroy() {
        cancelled = true
        projection?.stop()
        stopForeground(STOP_FOREGROUND_REMOVE)
        super.onDestroy()
    }

    private fun capture(session: MediaProjection, target: String, uid: Int) {
        val file = File(filesDir, "probe.wav")
        Files.deleteIfExists(file.toPath())
        val source = AudioPlaybackCaptureConfiguration.Builder(session)
            .addMatchingUid(uid)
            .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
            .addMatchingUsage(AudioAttributes.USAGE_GAME)
            .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
            .build()
        val format = AudioFormat.Builder().setEncoding(AudioFormat.ENCODING_PCM_16BIT)
            .setChannelMask(AudioFormat.CHANNEL_IN_MONO).setSampleRate(RATE).build()
        val recorder = AudioRecord.Builder().setAudioPlaybackCaptureConfig(source)
            .setAudioFormat(format).setBufferSizeInBytes(RATE).build()
        val pcm = ShortArray(RATE * SECONDS)
        var count = 0
        var tone: AudioTrack? = null
        try {
            recorder.startRecording()
            check(recorder.recordingState == AudioRecord.RECORDSTATE_RECORDING)
            if (target == "tone" || target == "blocked") {
                tone = testTone(target == "blocked")
                tone.play()
            }
            val end = SystemClock.elapsedRealtime() + 1000L * SECONDS
            while (!cancelled && SystemClock.elapsedRealtime() < end && count < pcm.size) {
                val n = recorder.read(pcm, count, min(4800, pcm.size - count), AudioRecord.READ_NON_BLOCKING)
                check(n >= 0)
                count += n
                if (n == 0) Thread.sleep(10)
            }
        } finally {
            tone?.release()
            recorder.release()
        }
        if (cancelled) {
            status("Stopped · no WAV saved")
            return
        }
        check(count > 0)
        val peak = (0 until count).maxOf { abs(pcm[it].toInt()) }
        file.outputStream().use { it.write(wav(pcm, count)) }
        status("$target · $count samples · peak $peak")
    }
}

private fun testTone(blocked: Boolean): AudioTrack {
    val wave = ShortArray(RATE) { (sin(2 * PI * 440 * it / RATE) * 5000).toInt().toShort() }
    val policy = if (blocked) AudioAttributes.ALLOW_CAPTURE_BY_NONE else AudioAttributes.ALLOW_CAPTURE_BY_ALL
    val track = AudioTrack.Builder().setTransferMode(AudioTrack.MODE_STATIC)
        .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
            .setAllowedCapturePolicy(policy).build())
        .setAudioFormat(AudioFormat.Builder().setSampleRate(RATE).setEncoding(AudioFormat.ENCODING_PCM_16BIT)
            .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
        .setBufferSizeInBytes(wave.size * 2).build()
    track.write(wave, 0, wave.size)
    track.setLoopPoints(0, wave.size, SECONDS - 1)
    return track
}

private fun wav(samples: ShortArray, n: Int): ByteArray {
    val buffer = ByteBuffer.allocate(44 + n * 2).order(ByteOrder.LITTLE_ENDIAN)
    buffer.put("RIFF".toByteArray()).putInt(36 + n * 2).put("WAVEfmt ".toByteArray()).putInt(16)
    buffer.putShort(1).putShort(1).putInt(RATE).putInt(RATE * 2).putShort(2).putShort(16)
    buffer.put("data".toByteArray()).putInt(n * 2)
    buffer.asShortBuffer().put(samples, 0, n)
    return buffer.array()
}
