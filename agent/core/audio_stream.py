"""
Single-Owner Audio Stream for VoicePilot.
Ensures exactly ONE sounddevice.InputStream exists in the process.
The audio callback only pushes data to an internal queue / ring buffer.
Supports muting during TTS output and a cooldown refractory period.
"""
import collections
import logging
import queue
import threading
import time
from typing import Callable, List, Optional
import numpy as np
import sounddevice as sd
from agent.speech.stt import get_real_mic_device

logger = logging.getLogger(__name__)


class AudioStreamManager:
    """Central singleton managing hardware microphone capture."""

    _instance: Optional["AudioStreamManager"] = None
    _singleton_lock = threading.Lock()

    @classmethod
    def get_instance(cls, sample_rate: int = 16000, device_index: Optional[int] = None) -> "AudioStreamManager":
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = cls(sample_rate=sample_rate, device_index=device_index)
            return cls._instance

    def __init__(self, sample_rate: int = 16000, device_index: Optional[int] = None, ring_buffer_seconds: float = 10.0):
        self.sample_rate = sample_rate
        self.device_index = device_index if device_index is not None else get_real_mic_device()
        self.buffer_size = int(sample_rate * ring_buffer_seconds)

        self._stream: Optional[sd.InputStream] = None
        self._is_running = False
        self._is_muted = False
        self._mute_cooldown_until: float = 0.0
        self._lock = threading.RLock()

        # Thread-safe chunk queue for active listeners
        self._chunk_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=500)
        # Ring buffer holding recent audio (for rolling analysis)
        self._ring_buffer = collections.deque(maxlen=int(ring_buffer_seconds * 20))  # approx chunks

        # External subscriber callbacks for streaming consumers (e.g. WakeWord)
        self._frame_subscribers: List[Callable[[np.ndarray], None]] = []

    def start(self) -> None:
        """Starts the single hardware InputStream."""
        with self._lock:
            if self._is_running:
                return

            def _audio_callback(indata, frames, time_info, status):
                now = time.time()
                if self._is_muted or now < self._mute_cooldown_until:
                    return

                chunk = indata.copy().flatten()
                self._ring_buffer.append(chunk)

                # Push to queue (drop oldest if full)
                try:
                    self._chunk_queue.put_nowait(chunk)
                except queue.Full:
                    try:
                        self._chunk_queue.get_nowait()
                    except queue.Empty:
                        pass
                    self._chunk_queue.put_nowait(chunk)

                # Notify streaming subscribers
                for sub in list(self._frame_subscribers):
                    try:
                        sub(chunk)
                    except Exception as e:
                        logger.error(f"[AudioStream] Subscriber error: {e}")

            try:
                self._stream = sd.InputStream(
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="float32",
                    device=self.device_index,
                    callback=_audio_callback,
                    blocksize=1280  # 80ms chunks at 16kHz
                )
                self._stream.start()
                self._is_running = True
                logger.info(f"[AudioStream] Mic stream started on device {self.device_index} @ {self.sample_rate}Hz")
            except Exception as e:
                logger.error(f"[AudioStream] Failed to start microphone stream: {e}")
                self._is_running = False
                raise

    def stop(self) -> None:
        """Stops and closes the InputStream."""
        with self._lock:
            if not self._is_running:
                return
            self._is_running = False
            if self._stream:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception as e:
                    logger.warning(f"[AudioStream] Stream close warning: {e}")
                finally:
                    self._stream = None
            logger.info("[AudioStream] Mic stream stopped")

    def mute(self, cooldown_after_unmute: float = 0.3) -> None:
        """Mutes mic input (used while TTS is speaking)."""
        with self._lock:
            self._is_muted = True
            self._cooldown_time = cooldown_after_unmute

    def unmute(self) -> None:
        """Unmutes mic input and initiates a refractory cooldown."""
        with self._lock:
            self._is_muted = False
            cooldown = getattr(self, "_cooldown_time", 0.3)
            self._mute_cooldown_until = time.time() + cooldown

    def clear_queue(self) -> None:
        """Flushes any accumulated chunks from the queue."""
        while not self._chunk_queue.empty():
            try:
                self._chunk_queue.get_nowait()
            except queue.Empty:
                break

    def read_chunk(self, timeout: float = 0.5) -> Optional[np.ndarray]:
        """Read a single audio chunk from the queue."""
        try:
            return self._chunk_queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def subscribe_frames(self, callback: Callable[[np.ndarray], None]) -> Callable[[], None]:
        """Registers a callback receiving streaming audio chunks."""
        with self._lock:
            self._frame_subscribers.append(callback)

        def unsubscribe():
            with self._lock:
                if callback in self._frame_subscribers:
                    self._frame_subscribers.remove(callback)

        return unsubscribe

    @property
    def is_running(self) -> bool:
        return self._is_running
