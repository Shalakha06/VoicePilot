"""
Push-to-Talk & Continuous-Conversation Wake-Word Speech-to-Text for VoicePilot.
Say 'Hey VoicePilot' once to wake up, then converse across unlimited turns
until you say 'go to sleep', 'stop listening', or 'exit voicepilot'.
"""
import re
import threading
import time
from typing import Optional
import numpy as np
import sounddevice as sd
from faster_whisper import WhisperModel


WAKE_WORD_PREFIX = re.compile(
    r"^\s*(?:hey|hi|hello|ok|okay)?\s*voice[\s-]*pilot[\s,.:;!?-]*",
    re.IGNORECASE,
)
WAKE_WORD_ANYWHERE = re.compile(
    r"\b(?:hey|hi|hello|ok|okay)?\s*voice[\s-]*pilot\b",
    re.IGNORECASE,
)


def get_real_mic_device() -> int:
    """Finds physical microphone (Nirvana Crystl, Intel Array, etc.), avoiding DroidCam."""
    devices = sd.query_devices()
    priority_keywords = ["nirvana", "crystl", "intel", "realtek", "array", "headset"]
    exclude_keywords = ["droidcam", "virtual", "stereo mix", "mapper"]

    for idx, dev in enumerate(devices):
        name = dev["name"].lower()
        if dev["max_input_channels"] > 0 and not any(ex in name for ex in exclude_keywords):
            if any(pk in name for pk in priority_keywords):
                return idx

    for idx, dev in enumerate(devices):
        if dev["max_input_channels"] > 0 and not any(ex in dev["name"].lower() for ex in exclude_keywords):
            return idx

    return sd.default.device[0]


class SpeechToText:
    def __init__(self, model_size: str = "small.en"):
        print(f"[STT] Initializing Faster-Whisper ({model_size})...")
        self.sample_rate = 16000
        self.device_index = get_real_mic_device()
        self.whisper = WhisperModel(model_size, device="cpu", compute_type="int8", cpu_threads=4)
        self._cooldown_until = 0.0

    def set_cooldown(self, seconds: float = 1.2) -> None:
        """Prevents VoicePilot's own TTS audio from bleeding into the next recording."""
        self._cooldown_until = max(self._cooldown_until, time.monotonic() + max(0.0, seconds))

    def _wait_cooldown(self) -> None:
        now = time.monotonic()
        if now < self._cooldown_until:
            time.sleep(self._cooldown_until - now)

    def _normalize_audio(self, audio: np.ndarray) -> np.ndarray:
        peak = float(np.max(np.abs(audio))) if audio.size > 0 else 0.0
        if peak > 0.01:
            return np.clip(audio * (0.70 / peak), -1.0, 1.0)
        return audio

    def _transcribe_array(self, audio: np.ndarray, prompt_hint: str = "") -> str:
        if audio.size == 0 or float(np.max(np.abs(audio))) < 0.002:
            return ""

        segments, _ = self.whisper.transcribe(
            audio,
            beam_size=5,
            best_of=3,
            temperature=0.0,
            language="en",
            vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=400),
            condition_on_previous_text=False,
            no_speech_threshold=0.6,
            initial_prompt=prompt_hint or (
                "VoicePilot commands for Google Docs, Gmail, and WhatsApp: create doc, write text, "
                "heading 1, bullet list, send email, send WhatsApp message."
            ),
        )
        return " ".join(s.text.strip() for s in segments if s.text and s.text.strip()).strip()

    def listen_for_wake_word(
        self,
        slice_seconds: float = 2.6,
        stop_event: Optional[threading.Event] = None,
    ) -> Optional[str]:
        """Listens for 'Hey VoicePilot' / 'VoicePilot' when VoicePilot is asleep."""
        print("\n[WAKE] Sleeping — say 'Hey VoicePilot' to start conversation (Ctrl+C to exit)...")
        samples = int(self.sample_rate * slice_seconds)

        while not (stop_event and stop_event.is_set()):
            now = time.monotonic()
            if now < self._cooldown_until:
                time.sleep(min(0.2, self._cooldown_until - now))
                continue

            try:
                audio = sd.rec(
                    samples,
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="float32",
                    device=self.device_index,
                    blocking=True,
                ).flatten()
            except Exception as exc:
                print(f"[WAKE] Mic read retry after error: {exc}")
                time.sleep(0.3)
                continue

            if stop_event and stop_event.is_set():
                return None

            if float(np.max(np.abs(audio))) < 0.0035:
                continue

            heard = self._transcribe_array(audio, prompt_hint="Hey VoicePilot, open Google Docs.")
            if heard and WAKE_WORD_ANYWHERE.search(heard):
                print(f"[WAKE] Activated! (Heard: \"{heard}\")")
                inline_cmd = WAKE_WORD_PREFIX.sub("", heard).strip()
                if WAKE_WORD_ANYWHERE.fullmatch(inline_cmd):
                    return ""
                return inline_cmd

        return None

    def record_immediately_until_enter(self) -> np.ndarray:
        """Starts recording immediately (no initial ENTER) and stops when user presses ENTER."""
        self._wait_cooldown()
        print("\n[MIC] Active conversation — speak your command, then press ENTER when done...")

        recorded_chunks = []
        is_recording = True

        def callback(indata, frames, time_info, status):
            if is_recording:
                recorded_chunks.append(indata.copy())

        with sd.InputStream(
            samplerate=self.sample_rate,
            channels=1,
            dtype="float32",
            device=self.device_index,
            callback=callback,
        ):
            input()
            is_recording = False

        if not recorded_chunks:
            return np.array([], dtype=np.float32)

        audio = np.concatenate(recorded_chunks, axis=0).flatten()
        return self._normalize_audio(audio)

    def record_until_enter(self) -> np.ndarray:
        """Push-to-talk fallback: records from mic until user hits Enter in terminal."""
        input("\n[MIC] Press ENTER to start speaking...")
        print("[MIC] Listening... (Press ENTER again when done speaking)")

        recorded_chunks = []
        is_recording = True

        def callback(indata, frames, time_info, status):
            if is_recording:
                recorded_chunks.append(indata.copy())

        with sd.InputStream(
            samplerate=self.sample_rate,
            channels=1,
            dtype="float32",
            device=self.device_index,
            callback=callback,
        ):
            input()
            is_recording = False

        if not recorded_chunks:
            return np.array([], dtype=np.float32)

        audio = np.concatenate(recorded_chunks, axis=0).flatten()
        return self._normalize_audio(audio)

    def listen_and_transcribe(
        self,
        use_wake_word: bool = False,
        require_wake: bool = True,
        stop_event: Optional[threading.Event] = None,
    ) -> str:
        if use_wake_word:
            if require_wake:
                inline_cmd = self.listen_for_wake_word(stop_event=stop_event)
                if inline_cmd is None:
                    return ""
                if len(inline_cmd.split()) >= 3:
                    return inline_cmd
            audio = self.record_immediately_until_enter()
        else:
            audio = self.record_until_enter()

        if audio.size == 0 or np.max(np.abs(audio)) < 0.002:
            return ""

        print("[STT] Transcribing speech...")
        return self._transcribe_array(audio)