import { useCallback, useLayoutEffect, useRef, useState } from "react";
import type { AudioSendStats, StopDrainMode, WSMessage } from "../types";
import type { AudioTrack } from "./useAudioCapture";

export type WSStatus = "disconnected" | "connecting" | "connected" | "error";

/**
 * How a stop wait ended.
 *
 * "still_processing" is the honest middle case the old boolean could not say:
 * the backend never answered, but it never hung up either, so the call is very
 * likely finishing without us. Reporting that as failure is what produced a
 * connection-lost banner and a resume prompt on a call the user just ended.
 */
export type StopOutcome = "completed" | "still_processing" | "disconnected";

// How long the client waits for ANY traffic before assuming silence. Rearmed by
// every message, so this bounds a gap between messages, not the whole drain.
export const STOP_SILENCE_TIMEOUT_MS = 180000;

/**
 * Manages a WebSocket connection to the backend for a single call session.
 * Handles binary frames (audio) and JSON messages (questions, transcripts, status).
 */
export function useWebSocket(onMessage: (message: WSMessage, sessionId: string) => void) {
  const handler = useRef(onMessage);
  useLayoutEffect(() => { handler.current = onMessage; }, [onMessage]);
  const [status, setStatus] = useState<WSStatus>("disconnected");
  const wsRef = useRef<WebSocket | null>(null);
  const connectionTokenRef = useRef(0);
  const stopCompletionRef = useRef<((outcome: StopOutcome) => void) | null>(null);
  const stopTimeoutRef = useRef<number | null>(null);
  const audioStatsRef = useRef<AudioSendStats>({
    chunksSent: 0,
    bytesSent: 0,
    chunksDropped: 0,
    lastSentAt: null,
  });

  const resetAudioStats = useCallback(() => {
    const empty = {
      chunksSent: 0,
      bytesSent: 0,
      chunksDropped: 0,
      lastSentAt: null,
    };
    audioStatsRef.current = empty;
  }, []);

  const resolveStop = useCallback((outcome: StopOutcome) => {
    if (stopTimeoutRef.current !== null) {
      window.clearTimeout(stopTimeoutRef.current);
      stopTimeoutRef.current = null;
    }
    stopCompletionRef.current?.(outcome);
    stopCompletionRef.current = null;
  }, []);

  // Silence, not duration, is what says the backend is gone. The deadline is
  // rearmed by every message, so a drain that legitimately runs for minutes
  // keeps its wait alive as long as progress or heartbeats are arriving
  // (ALP-171: a fixed 180s timer abandoned a drain that took four twenty).
  const armStopDeadline = useCallback(() => {
    if (stopCompletionRef.current === null) return;
    if (stopTimeoutRef.current !== null) window.clearTimeout(stopTimeoutRef.current);
    stopTimeoutRef.current = window.setTimeout(
      () => resolveStop("still_processing"),
      STOP_SILENCE_TIMEOUT_MS,
    );
  }, [resolveStop]);

  const connect = useCallback((sessionId: string) => {
    connectionTokenRef.current += 1;
    const token = connectionTokenRef.current;

    if (wsRef.current) {
      wsRef.current.close();
    }

    setStatus("connecting");
    resetAudioStats();

    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${protocol}//${window.location.host}/ws/${encodeURIComponent(sessionId)}`);
    ws.binaryType = "arraybuffer";
    wsRef.current = ws;

    ws.onopen = () => {
      if (connectionTokenRef.current !== token) return;
      setStatus("connected");
    };

    ws.onmessage = (event: MessageEvent) => {
      if (connectionTokenRef.current !== token) return;

      if (event.data instanceof ArrayBuffer) {
        // Binary frame = audio out; ignored here, handled by caller if needed
        return;
      }

      let msg: WSMessage;
      try {
        msg = JSON.parse(event.data as string) as WSMessage;
        // Any traffic proves the backend is alive and working.
        armStopDeadline();
        if (msg.type === "status" && msg.data.state === "completed") {
          resolveStop("completed");
        }
      } catch {
        console.warn("Unparseable WebSocket message");
        return;
      }
      handler.current(msg, sessionId);
    };

    ws.onerror = () => {
      if (connectionTokenRef.current !== token) return;
      setStatus("error");
    };

    ws.onclose = () => {
      if (connectionTokenRef.current !== token) return;
      resolveStop("disconnected");
      setStatus("disconnected");
      wsRef.current = null;
    };
  }, [armStopDeadline, resolveStop, resetAudioStats]);

  const disconnect = useCallback(() => {
    connectionTokenRef.current += 1;
    resolveStop("disconnected");
    if (wsRef.current) {
      wsRef.current.close();
      wsRef.current = null;
    }
    setStatus("disconnected");
  }, [resolveStop]);

  const sendAudio = useCallback((data: ArrayBuffer, track: 0 | 1 = 0) => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      // 1-byte track prefix: 0 = mic, 1 = system audio
      const framed = new Uint8Array(1 + data.byteLength);
      framed[0] = track;
      framed.set(new Uint8Array(data), 1);
      wsRef.current.send(framed.buffer);
      audioStatsRef.current = {
        ...audioStatsRef.current,
        chunksSent: audioStatsRef.current.chunksSent + 1,
        bytesSent: audioStatsRef.current.bytesSent + data.byteLength,
        lastSentAt: new Date().toISOString(),
      };
    } else {
      audioStatsRef.current = {
        ...audioStatsRef.current,
        chunksDropped: audioStatsRef.current.chunksDropped + 1,
      };
    }
  }, []);

  const sendDirective = useCallback((text: string) => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: "directive", text }));
    }
  }, []);

  const sendTrackState = useCallback((track: AudioTrack, active: boolean) => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: "track_state", track, active }));
    }
  }, []);

  const sendStop = useCallback((drain: StopDrainMode = "full") => {
    if (wsRef.current?.readyState !== WebSocket.OPEN) {
      return Promise.resolve<StopOutcome>("disconnected");
    }

    return new Promise<StopOutcome>((resolve) => {
      resolveStop("disconnected");
      stopCompletionRef.current = resolve;
      armStopDeadline();
      // A bare stop keeps the backend's full drain; only send the drain field
      // when requesting the shorter pipeline (backward compatible).
      const payload = drain === "full" ? { type: "stop" } : { type: "stop", drain };
      wsRef.current?.send(JSON.stringify(payload));
    });
  }, [resolveStop, armStopDeadline]);

  return { connect, disconnect, sendAudio, sendDirective, sendTrackState, sendStop, status, audioStatsRef };
}
