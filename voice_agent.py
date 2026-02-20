# agent_app.py
import os
import re
import sys
import time
import wave
import queue
import threading
import subprocess
import shutil
from pathlib import Path
from typing import Optional

import numpy as np
import sounddevice as sd
from faster_whisper import WhisperModel
from word2number import w2n

# -----------------------------
# Helpers
# -----------------------------
def bundled_bin(name: str) -> str:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return str(Path(sys._MEIPASS) / name)
    return name

def resolve_bin(name: str) -> str:
    """Prefer system binary if present, otherwise fall back to bundled."""
    p = shutil.which(name)
    return p if p else bundled_bin(name)

# -----------------------------
# Config / globals
# -----------------------------
WORKDIR = Path.home() / "AgentWork"
WORKDIR.mkdir(exist_ok=True)

state = {
    "video": None,     # Path
    "cursor": 0.0,
    "segments": [],
    "final": None,
    "last_action": None,
    "last_output": None,
}

WAKE_TIMEOUT_S = 45.0
_last_wake_time = 0.0

model: Optional[WhisperModel] = None
STOP_EVENT = threading.Event()

PLAYER_PROC: Optional[subprocess.Popen] = None
PLAYER_LOCK = threading.Lock()

# -----------------------------
# Utilities
# -----------------------------
def speak(msg: str, voice: str = "Samantha"):
    try:
        subprocess.Popen([resolve_bin("say"), "-v", voice, msg],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass

def split_commands(command: str) -> list[str]:
    parts = re.split(r"\bthen\b|\band\b|,|;", command, flags=re.IGNORECASE)
    return [p.strip() for p in parts if p.strip()]

def ensure_model():
    global model
    if model is None:
        print("🧠 Loading Whisper model...")
        # tiny = very fast on CPU. Use "base" or "small" for accuracy if you have power.
        model = WhisperModel("tiny", device="cpu", compute_type="int8")
        print("✅ Whisper model loaded.")

# -----------------------------
# WAV helper (no ffmpeg needed)
# -----------------------------
def write_wav_pcm16(path: Path, audio_f32: np.ndarray, fs: int = 16000) -> None:
    audio_f32 = np.clip(audio_f32, -1.0, 1.0)
    audio_i16 = (audio_f32 * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(fs)
        wf.writeframes(audio_i16.tobytes())

# -----------------------------
# Video helpers (non-blocking)
# -----------------------------
def _ffplay_path() -> str:
    p = shutil.which("ffplay")
    return p if p else bundled_bin("ffplay")

def stop_playback():
    global PLAYER_PROC
    with PLAYER_LOCK:
        if PLAYER_PROC and PLAYER_PROC.poll() is None:
            try:
                PLAYER_PROC.terminate()
            except Exception:
                pass
        PLAYER_PROC = None

def play_full_from_cursor():
    """
    Non-blocking playback from state['cursor'] (keeps mic loop alive).
    IMPORTANT: do NOT use '-nostdin' since that flagged an error on your mac.
    We instead detach stdin via subprocess.
    """
    global PLAYER_PROC

    if not state.get("video"):
        print("❌ No video loaded.")
        return

    stop_playback()

    cmd = [
        _ffplay_path(),
        "-autoexit",
        "-ss", str(state.get("cursor", 0.0)),
        str(state["video"]),
    ]

    # Run detached so it doesn't steal terminal input
    with PLAYER_LOCK:
        PLAYER_PROC = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True
        )

    # quick check if ffplay dies immediately
    time.sleep(0.15)
    with PLAYER_LOCK:
        if PLAYER_PROC and PLAYER_PROC.poll() is not None:
            print(f"❌ ffplay exited immediately (code={PLAYER_PROC.returncode})")
            PLAYER_PROC = None
            return

    print("▶️ Playing (non-blocking)…")

def preview_from_cursor(seconds: int = 8):
    """
    Blocking preview (used by a GUI or debug). This runs ffplay for `seconds`.
    """
    if not state.get("video"):
        print("❌ No video loaded.")
        return

    cmd = [
        _ffplay_path(),
        "-autoexit",
        "-ss", str(state.get("cursor", 0.0)),
        "-t", str(seconds),
        str(state["video"]),
    ]

    # Run and show ffplay output (helpful for debugging)
    subprocess.run(cmd, stdin=subprocess.DEVNULL)

# -----------------------------
# Find video on desktop helper
# -----------------------------
def find_desktop_video(name: str) -> Optional[Path]:
    desktop = Path.home() / "Desktop"
    candidate = desktop / name
    if candidate.exists():
        return candidate
    for ext in [".mp4", ".mov", ".m4v"]:
        p = desktop / f"{name}{ext}"
        if p.exists():
            return p
    return None

# -----------------------------
# Parsing helpers
# -----------------------------
def parse_seconds(text: str) -> Optional[float]:
    m = re.search(r"(\d+)", text)
    if m:
        return float(m.group(1))
    for w in text.split():
        try:
            return float(w2n.word_to_num(w))
        except Exception:
            pass
    return None

# -----------------------------
# Command handler
# -----------------------------
WAKE_RE = re.compile(r"^agent\s+(r|are|ar|or|our)\b")

def parse_and_execute(text: str):
    global _last_wake_time

    raw = (text or "").strip().lower()
    if not raw:
        return

    print(f"🗣️ Heard: {raw}")

    now = time.time()
    # normalize: keep just words and single spaces
    norm = re.sub(r"[^\w\s]", " ", raw)
    norm = re.sub(r"\s+", " ", norm).strip()
    # strip leading filler that sometimes appears
    norm = re.sub(r"^(and|then|ok|okay|so)\s+", "", norm).strip()

    if not norm:
        return

    wake_match = WAKE_RE.match(norm)
    in_wake_window = (now - _last_wake_time) <= WAKE_TIMEOUT_S

    if wake_match:
        _last_wake_time = now
        command_line = WAKE_RE.sub("", norm, count=1).strip()
        if not command_line:
            speak("Yes")
            return
    else:
        if not in_wake_window:
            print("…ignored (no wake word)")
            return

        # accept only if it starts like a command
        command_line = re.sub(r"^(please|okay|ok|then|and|so|the)\s+", "", norm).strip()
        if not re.match(r"^(open|load|play|preview|cut|stop|concat|compile|music|mix)\b", command_line):
            print("…ignored (wake window active, but not a command)")
            return
        _last_wake_time = now
        print(f"✅ Accepted without wake word (wake window refreshed to {WAKE_TIMEOUT_S:.0f}s).")

    # split into smaller commands
    commands = split_commands(command_line)
    for cmd in commands:
        cmd = cmd.strip().lower()
        if not cmd:
            continue

        print(f"➡️ Command chunk: {cmd}")

        # STOP playback only
        if cmd in ("stop video", "stop playback"):
            stop_playback()
            speak("Stopped.")
            continue

        # STOP agent
        if cmd in ("stop", "stop agent", "quit", "exit", "bye"):
            speak("Bye.")
            raise SystemExit

        # OPEN / LOAD file
        m = re.search(r"^(open|load)\s+(file\s+)?(.+)$", cmd)
        if m:
            name = m.group(3).strip()
            if name in ("", "file"):
                speak("Which file?")
                print("❓ Missing filename.")
                continue
            name = re.sub(r"^file\s+", "", name).strip()
            safe = re.sub(r"[^a-z0-9_.-]+", "", name)
            p = find_desktop_video(safe)
            if not p:
                speak(f"I cannot find {safe} on Desktop.")
                print(f"❌ Not found on Desktop: {safe}")
                continue
            state["video"] = p
            state["cursor"] = 0.0
            state["segments"] = []
            state["final"] = None
            state["last_action"] = f"open {safe}"
            state["last_output"] = str(p)
            speak(f"Loaded {safe}.")
            print(f"✅ Loaded: {p}")
            continue

        # PLAY full from cursor
        if cmd.startswith("play"):
            play_full_from_cursor()
            continue

        # PREVIEW (blocking short play)
        if cmd.startswith("preview"):
            preview_from_cursor()
            continue

        # CUT (example)
        if cmd.startswith("cut"):
            sec = parse_seconds(cmd)
            if sec is None:
                speak("How many seconds?")
                continue
            if not state["video"]:
                speak("Load a video first.")
                continue
            # simple cut implementation (not optimized here)
            speak(f"Cut {int(sec)} seconds (not implemented in this demo).")
            continue

        speak("I didn't understand that command.")
        print("❓ Unknown command:", cmd)

# -----------------------------
# Mic loop (recording, VAD, transcription)
# -----------------------------
def mic_level_bar(rms: float, width: int = 20) -> str:
    n = int(min(1.0, rms) * width)
    return "█" * n + " " * (width - n)

def record_until_silence(
    fs: int = 16000,
    max_seconds: float = 10.0,
    silence_seconds: float = 1.2,
    base_threshold: float = 0.012,
    min_speech_seconds: float = 0.45,
) -> np.ndarray:
    q: "queue.Queue[np.ndarray]" = queue.Queue()
    frames: list[np.ndarray] = []
    started = False
    speech_for = 0.0
    silent_for = 0.0

    def callback(indata, _frames, _time, _status):
        q.put(indata.copy())

    block = int(fs * 0.1)
    t0 = time.time()

    # calibrate noise floor for first ~0.4s
    calibrate_blocks = 4
    noise_vals = []

    print("🎙️ Listening… (say: 'Agent R …')  |  Ctrl+C to stop")
    with sd.InputStream(
        samplerate=fs,
        channels=1,
        dtype="float32",
        blocksize=block,
        callback=callback
    ):
        for _ in range(calibrate_blocks):
            if STOP_EVENT.is_set():
                break
            chunk = q.get()
            mono = chunk[:, 0]
            rms = float(np.sqrt(np.mean(mono * mono) + 1e-12))
            noise_vals.append(rms)

        noise_floor = (sum(noise_vals) / max(1, len(noise_vals))) if noise_vals else 0.0
        threshold = max(base_threshold, noise_floor * 3.0)

        while True:
            if STOP_EVENT.is_set():
                break
            if (time.time() - t0) >= max_seconds:
                break

            chunk = q.get()
            mono = chunk[:, 0]
            rms = float(np.sqrt(np.mean(mono * mono) + 1e-12))

            sys.stdout.write("\r" + "Mic: [" + mic_level_bar(rms) + f"]  rms={rms:.3f} thr={threshold:.3f}   ")
            sys.stdout.flush()

            frames.append(mono)

            if rms >= threshold:
                started = True
                speech_for += 0.1
                silent_for = 0.0
            else:
                if started:
                    silent_for += 0.1

            if started and speech_for >= min_speech_seconds and silent_for >= silence_seconds:
                break

    sys.stdout.write("\n")
    if not frames:
        return np.zeros((0,), dtype=np.float32)
    return np.concatenate(frames, axis=0)

def record_utterance(fs: int = 16000) -> Path:
    audio = record_until_silence(fs=fs)
    wav = WORKDIR / "utterance.wav"
    if audio.size == 0:
        wav.write_bytes(b"")
        return wav
    write_wav_pcm16(wav, audio, fs=fs)
    return wav

def transcribe(wav_path: Path) -> str:
    try:
        if not wav_path.exists() or wav_path.stat().st_size == 0:
            return ""
    except Exception:
        return ""

    ensure_model()
    # use VAD filter + fast config for better responsiveness
    segments, _info = model.transcribe(
        str(wav_path),
        beam_size=1,
        vad_filter=True,
        condition_on_previous_text=False,
        temperature=0.0
    )
    text = " ".join(s.text.strip() for s in segments).strip().lower()
    return text

def mic_main_loop():
    ensure_model()
    STOP_EVENT.clear()

    print("🎙️ Voice Agent ready. Say commands like:")
    print("  'Agent R open file test'  |  'Agent R play'")

    while not STOP_EVENT.is_set():
        wav = record_utterance()
        if STOP_EVENT.is_set():
            break
        text = transcribe(wav).strip()
        if STOP_EVENT.is_set():
            break
        if text:
            try:
                parse_and_execute(text)
            except SystemExit:
                break

    print("🛑 Mic loop exiting cleanly.")

# -----------------------------
# Entry point
# -----------------------------
def entry():
    if len(sys.argv) > 1 and not (sys.argv[1].startswith("-") and "multiprocessing" in " ".join(sys.argv)):
        cmd = " ".join(sys.argv[1:]).strip()
        print("✅ CLI MODE:", cmd)
        parse_and_execute(cmd)
        return
    mic_main_loop()

if __name__ == "__main__":
    entry()