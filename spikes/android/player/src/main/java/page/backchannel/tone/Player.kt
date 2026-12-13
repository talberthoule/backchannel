package page.backchannel.tone

import android.app.Activity
import android.app.Instrumentation
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.os.Bundle
import android.os.Process
import android.os.SystemClock
import java.io.File
import kotlin.math.PI
import kotlin.math.sin

/** A second UID with no access to Backchannel, the microphone or the network. */
class Player : Instrumentation() {
    private lateinit var mode: String

    override fun onCreate(arguments: Bundle) {
        mode = requireNotNull(arguments.getString("mode"))
        require(mode == "allowed" || mode == "blocked")
        start()
    }

    override fun onStart() {
        val rate = 48000
        val tone = ShortArray(rate / 10) { (sin(2 * PI * 660 * it / rate) * 4000).toInt().toShort() }
        val policy = if (mode == "blocked") AudioAttributes.ALLOW_CAPTURE_BY_NONE else AudioAttributes.ALLOW_CAPTURE_BY_ALL
        val track = AudioTrack.Builder()
            .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                .setAllowedCapturePolicy(policy).build())
            .setAudioFormat(AudioFormat.Builder().setSampleRate(rate)
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
            .setBufferSizeInBytes(rate / 2)
            .build()
        val status = File(targetContext.filesDir, "playing")
        val next = File(targetContext.filesDir, "playing.tmp")
        try {
            track.play()
            val deadline = SystemClock.elapsedRealtime() + 180_000
            var last = 0
            while (SystemClock.elapsedRealtime() < deadline) {
                check(track.write(tone, 0, tone.size) == tone.size)
                val frames = track.playbackHeadPosition
                if (frames - last >= rate / 4) {
                    // An advancing playback head distinguishes rejection from a dead player.
                    next.writeText("$mode ${Process.myUid()} $frames")
                    check(next.renameTo(status))
                    last = frames
                }
            }
        } finally {
            track.release()
            status.delete()
            next.delete()
            finish(Activity.RESULT_OK, Bundle())
        }
    }
}
