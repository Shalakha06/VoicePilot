"""
Speech-to-Text (STT) engine using Faster-Whisper (`small.en`, `int8`).
- Hands-free voice activity capture: starts on speech and auto-stops after ~1.3s of silence
  so you never lose text selection or window focus by clicking a button.
- Strict wake-word detection ('Hey VoicePilot').
- Normalizes spoken emails and punctuation cleanly.
"""
import logging
import re
import threading
import time
from typing import List, Optional

import numpy as np

try:
    import sounddevice as sd
except ImportError:  # pragma: no cover
    sd = None

from faster_whisper import WhisperModel

logger = logging.getLogger("VoicePilot.STT")

WAKE_VARIANTS = (
    "hey voicepilot",
    "hey voice pilot",
    "hey boys pilot",
    "a voice pilot",
    "voicepilot",
    "voice pilot",
)

SILENCE_HALLUCINATIONS = {
    "",
    "hello",
    "hi",
    "hey",
    "you",
    "thank you",
    "thanks for watching",
    "subscribe",
    "bye",
    "okay",
    "oh",
    "uh",
    "um",
    "hmm",
}

PHONETIC_LETTERS = {
    "aye": "a", "bee": "b", "be": "b", "cee": "c", "see": "c", "sea": "c",
    "dee": "d", "ee": "e", "eff": "f", "ef": "f", "gee": "g", "aitch": "h",
    "eye": "i", "jay": "j", "kay": "k", "el": "l", "em": "m", "en": "n",
    "oh": "o", "pee": "p", "cue": "q", "queue": "q", "are": "r", "ess": "s",
    "es": "s", "tee": "t", "tea": "t", "you": "u", "vee": "v",
    "double u": "w", "doubleyou": "w", "ex": "x", "why": "y", "zee": "z", "zed": "z",
}

COMMAND_PROMPT_HINT = (
    "Open Notepad, Chrome, Gmail, Google Docs, Google Calendar, WhatsApp, close tab, timer, volume, "
    "at, dot, comma, period, question mark, go to sleep, exit VoicePilot."
)

UI_STOP_LISTENING_EVENT = threading.Event()


def trigger_stop_listening() -> None:
    """Optional manual trigger if clicked on HUD."""
    UI_STOP_LISTENING_EVENT.set()


def get_real_mic_device() -> Optional[int]:
    """Finds the best physical input microphone index on Windows (skips virtual/loopback devices)."""
    if sd is None:
        return None
    try:
        devices = sd.query_devices()
        candidates: List[int] = []
        for idx, dev in enumerate(devices):
            if dev.get("max_input_channels", 0) > 0:
                name = str(dev.get("name", "")).lower()
                if any(bad in name for bad in ("droidcam", "stereo mix", "wave out", "mapper", "primary sound capture")):
                    continue
                candidates.append(idx)

        for idx in candidates:
            name = str(devices[idx].get("name", "")).lower()
            if any(good in name for good in ("microphone", "mic", "headset", "array", "realtek")):
                return idx

        if candidates:
            return candidates[0]
    except Exception:
        pass
    return None


from agent.core.events import event_bus  # noqa: E402


def _collapse_spelled_runs(text: str) -> str:
    if not text:
        return text
    tokens = text.split()
    out_tokens: List[str] = []
    letter_buf: List[str] = []

    def _flush_letters() -> None:
        if not letter_buf:
            return
        if len(letter_buf) >= 2:
            out_tokens.append("".join(letter_buf))
        else:
            out_tokens.append(letter_buf[0])
        letter_buf.clear()

    for tok in tokens:
        clean = re.sub(r"[^A-Za-z0-9]", "", tok).lower()
        if len(clean) == 1 and clean.isalpha():
            letter_buf.append(clean)
        elif clean in PHONETIC_LETTERS and tok.lower() in PHONETIC_LETTERS:
            letter_buf.append(PHONETIC_LETTERS[tok.lower()])
        else:
            _flush_letters()
            out_tokens.append(tok)

    _flush_letters()
    return " ".join(out_tokens)


def _normalize_emails_and_symbols(text: str) -> str:
    if not text:
        return text

    out = _collapse_spelled_runs(text)
    out = re.sub(r"\b(?:underscore)\b", "_", out, flags=re.IGNORECASE)
    out = re.sub(r"\b(?:hyphen|dash)\b", "-", out, flags=re.IGNORECASE)
    out = re.sub(r"\b(?:plus)\b", "+", out, flags=re.IGNORECASE)

    def _clean_email_match(match: re.Match) -> str:
        raw = match.group(0)
        cleaned = re.sub(r"\s+(?:dot|\.)\s+", ".", raw, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*(?:@|\bat\b)\s*", "@", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+", "", cleaned)
        return cleaned

    out = re.sub(
        r"\b[A-Za-z0-9._%+-]+\s*(?:@|\bat\b)\s*[A-Za-z0-9._%+-]+(?:\s*(?:\.|\bdot\b)\s*[A-Za-z0-9._%+-]+)+",
        _clean_email_match,
        out,
        flags=re.IGNORECASE,
    )

    punct_map = [
        (r"\b(?:question\s+mark)\b", "?"),
        (r"\b(?:exclamation\s+mark|exclamation\s+point)\b", "!"),
        (r"\b(?:full\s+stop|period)\b", "."),
        (r"\bcomma\b", ","),
        (r"\bsemicolon\b", ";"),
        (r"\bcolon\b", ":"),
        (r"\b(?:new\s+line|newline)\b", "\n"),
    ]

    for pattern, symbol in punct_map:
        out = re.sub(rf"\s*{pattern}\s*", f"{symbol} ", out, flags=re.IGNORECASE)

    out = re.sub(r"\s+([?.!,;:])", r"\1", out)
    out = re.sub(r"[ \t]{2,}", " ", out).strip()
    return out


class SpeechToText:
    def __init__(self, model_size: str = "small.en", device_index: Optional[int] = None):
        self.model_size = model_size
        self.device_index = device_index if device_index is not None else get_real_mic_device()
        self.sample_rate = 16000
        self._cooldown_until = 0.0

        logger.info(f"[STT] Loading Faster-Whisper model '{model_size}' (int8)...")
        self.model = WhisperModel(model_size, device="cpu", compute_type="int8")

        dev_label = "Default"
        if sd is not None and self.device_index is not None:
            try:
                dev_label = f"[{self.device_index}] {sd.query_devices()[self.device_index]['name']}"
            except Exception:
                dev_label = str(self.device_index)
        logger.info(f"[STT] Model ready. Using input device: {dev_label}")

    def set_cooldown(self, seconds: float) -> None:
        self._cooldown_until = max(self._cooldown_until, time.time() + max(0.0, float(seconds)))

    def _wait_cooldown(self, stop_event: Optional[threading.Event] = None) -> None:
        while time.time() < self._cooldown_until:
            if stop_event is not None and stop_event.is_set():
                return
            time.sleep(0.05)

    def _record_fixed_window(
        self,
        seconds: float = 3.2,
        stop_event: Optional[threading.Event] = None,
    ) -> Optional[np.ndarray]:
        """Captures a short fixed window for wake-word detection."""
        if sd is None:
            return None

        block_dur = 0.1
        block_samples = int(self.sample_rate * block_dur)
        chunks: List[np.ndarray] = []
        elapsed = 0.0

        try:
            with sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
                blocksize=block_samples,
                device=self.device_index,
            ) as stream:
                while elapsed < seconds:
                    if stop_event is not None and stop_event.is_set():
                        return None
                    data, _ = stream.read(block_samples)
                    if data is not None and data.size > 0:
                        chunks.append(np.asarray(data[:, 0], dtype=np.float32).copy())
                    elapsed += block_dur
        except Exception as e:
            logger.error(f"[STT] InputStream error on device {self.device_index}: {e}")
            return None

        if not chunks:
            return None
        return np.concatenate(chunks, axis=0)

    def _record_handsfree_utterance(
        self,
        max_seconds: float = 20.0,
        silence_stop_sec: float = 1.35,
        stop_event: Optional[threading.Event] = None,
    ) -> Optional[np.ndarray]:
        """
        Hands-free utterance capture:
        - Keeps pre-roll buffer so the first syllable is never clipped.
        - Begins utterance on speech onset and automatically stops after `silence_stop_sec`
          of silence—no button click or ENTER press needed, so text selection stays intact.
        """
        if sd is None:
            return None

        UI_STOP_LISTENING_EVENT.clear()
        block_dur = 0.1
        block_samples = int(self.sample_rate * block_dur)
        pre_roll: List[np.ndarray] = []
        chunks: List[np.ndarray] = []

        speech_started = False
        silence_elapsed = 0.0
        total_elapsed = 0.0
        speech_rms_threshold = 0.008

        try:
            with sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="float32",
                blocksize=block_samples,
                device=self.device_index,
            ) as stream:
                while total_elapsed < max_seconds:
                    if stop_event is not None and stop_event.is_set():
                        return None
                    if UI_STOP_LISTENING_EVENT.is_set():
                        UI_STOP_LISTENING_EVENT.clear()
                        break

                    data, _ = stream.read(block_samples)
                    if data is None or data.size == 0:
                        total_elapsed += block_dur
                        continue

                    mono = np.asarray(data[:, 0], dtype=np.float32).copy()
                    rms = float(np.sqrt(np.mean(np.square(mono))))

                    if not speech_started:
                        pre_roll.append(mono)
                        if len(pre_roll) > 5:  # Keep last 0.5s before speech starts
                            pre_roll.pop(0)
                        if rms >= speech_rms_threshold:
                            speech_started = True
                            chunks.extend(pre_roll)
                            silence_elapsed = 0.0
                    else:
                        chunks.append(mono)
                        if rms >= speech_rms_threshold:
                            silence_elapsed = 0.0
                        else:
                            silence_elapsed += block_dur
                            if silence_elapsed >= silence_stop_sec:
                                break

                    total_elapsed += block_dur
        except Exception as e:
            logger.error(f"[STT] Hands-free InputStream error on device {self.device_index}: {e}")
            return None

        if not chunks or not speech_started:
            return None
        return np.concatenate(chunks, axis=0)

    def _normalize_gain(self, audio: np.ndarray) -> np.ndarray:
        peak = float(np.max(np.abs(audio)))
        if 0.001 <= peak < 0.15:
            gain = min(8.0, 0.25 / peak)
            return np.clip(audio * gain, -1.0, 1.0).astype(np.float32)
        return audio

    def _transcribe_array(
        self,
        audio: np.ndarray,
        prompt_hint: str = COMMAND_PROMPT_HINT,
        format_text: bool = True,
        beam_size: int = 2,
    ) -> str:
        if audio is None or audio.size == 0:
            return ""

        peak = float(np.max(np.abs(audio)))
        rms = float(np.sqrt(np.mean(np.square(audio))))
        if peak < 0.003 or rms < 0.0008:
            return ""

        boosted = self._normalize_gain(audio)
        segments, _ = self.model.transcribe(
            boosted,
            language="en",
            beam_size=beam_size,
            vad_filter=False,
            condition_on_previous_text=False,
            initial_prompt=prompt_hint,
        )
        raw = " ".join(seg.text.strip() for seg in segments if seg.text).strip()
        if not raw:
            return ""

        if format_text:
            return _normalize_emails_and_symbols(raw)
        return raw

    def _contains_wake_word(self, text: str) -> bool:
        cleaned = re.sub(r"[^a-z0-9\s]", "", (text or "").lower()).strip()
        if not cleaned or cleaned in SILENCE_HALLUCINATIONS:
            return False
        if "pilot" not in cleaned and "voicepilot" not in cleaned:
            return False
        return any(variant in cleaned for variant in WAKE_VARIANTS)

    def _strip_wake_word(self, text: str) -> str:
        cleaned = (text or "").strip()
        pattern = re.compile(
            r"^\s*(?:hey\s*,?\s*|a\s+)?(?:voice\s*pilot|boys\s*pilot)\s*[,:.!?-]?\s*",
            re.IGNORECASE,
        )
        return pattern.sub("", cleaned, count=1).strip()

    def listen_and_transcribe(
        self,
        use_wake_word: bool = True,
        require_wake: bool = True,
        stop_event: Optional[threading.Event] = None,
    ) -> str:
        self._wait_cooldown(stop_event=stop_event)

        if use_wake_word and require_wake:
            print("\n[STANDBY] Say 'Hey VoicePilot' to activate...")
            while stop_event is None or not stop_event.is_set():
                audio = self._record_fixed_window(seconds=3.2, stop_event=stop_event)
                if audio is None:
                    continue

                rms = float(np.sqrt(np.mean(np.square(audio))))
                if rms < 0.0018:
                    continue

                heard = self._transcribe_array(
                    audio,
                    prompt_hint="Hey VoicePilot.",
                    format_text=False,
                    beam_size=1,
                )
                if not heard:
                    continue

                print(f"[WAKE CHECK] Heard: \"{heard}\"")
                if self._contains_wake_word(heard):
                    event_bus.publish(
                        "WAKE_ACTIVATED",
                        {"message": "Hands-free active! Speak anytime — auto-detects when you finish."},
                    )
                    print("\n[ACTIVATED] VoicePilot is awake (hands-free mode)!")
                    trailing = _normalize_emails_and_symbols(self._strip_wake_word(heard))
                    if len(trailing.split()) >= 2:
                        return trailing

                    print("[MIC] Hands-free listening — speak your command (auto-stops when you pause)...")
                    cmd_audio = self._record_handsfree_utterance(
                        max_seconds=20.0,
                        silence_stop_sec=1.35,
                        stop_event=stop_event,
                    )
                    return self._transcribe_array(
                        cmd_audio,
                        prompt_hint=COMMAND_PROMPT_HINT,
                        format_text=True,
                        beam_size=2,
                    )

            return ""

        print("[MIC] Hands-free listening — speak your command (auto-stops when you pause)...")
        audio = self._record_handsfree_utterance(
            max_seconds=20.0,
            silence_stop_sec=1.35,
            stop_event=stop_event,
        )
        return self._transcribe_array(
            audio,
            prompt_hint=COMMAND_PROMPT_HINT,
            format_text=True,
            beam_size=2,
        )