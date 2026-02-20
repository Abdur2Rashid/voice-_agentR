import time
import re
import queue
import sys
import subprocess
from pathlib import Path

from word2number import w2n
import sounddevice as sd
import numpy as np
from faster_whisper import WhisperModel


# -----------------------------
# PyInstaller helper
# -----------------------------
def bundled_bin(name: str) -> str:
    """
    When packaged by PyInstaller, binaries added via --add-binary land in sys._MEIPASS.
    This returns the bundled path when frozen, otherwise returns `name` (use PATH).
    """
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return str(Path(sys._MEIPASS) / name)
    return name


# -----------------------------
# Config / globals
# -----------------------------
WORKDIR = Path.home() / "AgentWork"
WORKDIR.mkdir(exist_ok=True)

state = {
    "video": None,
    "cursor": 0.0,
    "segments": [],
    "final": None,
    "last_action": None,
    "last_output": None,
}

model: WhisperModel | None = None  # lazy-loaded


# -----------------------------
# Utilities
# -----------------------------
def sh(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True)

def speak(msg: str, voice: str = "Samantha"):
    # macOS built-in TTS. Non-blocking.
    subprocess.Popen([bundled_bin("say"), "-v", voice, msg])

def split_commands(command: str) -> list[str]:
    parts = re.split(r"\bthen\b|\band\b|,|;", command, flags=re.IGNORECASE)
    return [p.strip() for p in parts if p.strip()]

def ensure_model():
    global model
    if model is None:
        print("🧠 Loading Whisper model...")
        model = WhisperModel("small", device="cpu", compute_type="int8")
        print("✅ Whisper model loaded.")


# -----------------------------
# Video helpers
# -----------------------------
def find_desktop_video(name: str) -> Path | None:
    desktop = Path.home() / "Desktop"

    # accept "test.mp4"
    candidate = desktop / name
    if candidate.exists():
        return candidate

    # accept "test"
    for ext in [".mp4", ".mov", ".m4v"]:
        p = desktop / f"{name}{ext}"
        if p.exists():
            return p
    return None

def preview_from_cursor(seconds: int = 8):
    if not state["video"]:
        print("❌ No video loaded.")
        return
    sh([bundled_bin("ffplay"), "-autoexit", "-ss", str(state["cursor"]), "-t", str(seconds), str(state["video"])])

def cut_next(duration_s: float) -> Path:
    if not state["video"]:
        raise RuntimeError("No video loaded")

    start = state["cursor"]
    out = WORKDIR / f"seg_{len(state['segments'])+1:02d}.mp4"

    sh([
        bundled_bin("ffmpeg"), "-y",
        "-ss", f"{start:.3f}",
        "-i", str(state["video"]),
        "-t", f"{duration_s:.3f}",
        "-c", "copy",
        str(out)
    ])

    state["segments"].append(out)
    state["cursor"] += duration_s
    return out

def concat_segments() -> Path:
    if not state["segments"]:
        raise RuntimeError("No segments to concat")

    listfile = WORKDIR / "concat_list.txt"
    listfile.write_text("\n".join([f"file '{p.as_posix()}'" for p in state["segments"]]) + "\n")

    out = WORKDIR / "cut_compilation.mp4"
    sh([
        bundled_bin("ffmpeg"), "-y",
        "-f", "concat", "-safe", "0",
        "-i", str(listfile),
        "-c", "copy",
        str(out)
    ])
    return out

def generate_soft_music(duration_s: float) -> Path:
    out = WORKDIR / "bgm.wav"
    sh([
        bundled_bin("ffmpeg"), "-y",
        "-f", "lavfi", "-i",
        f"aevalsrc=0.12*sin(2*PI*220*t)+0.08*sin(2*PI*277*t)+0.05*sin(2*PI*330*t):d={duration_s}",
        "-af", "lowpass=f=1200, aecho=0.8:0.9:60:0.2",
        str(out)
    ])
    return out

def mix_music(video_path: Path, music_path: Path) -> Path:
    out = WORKDIR / "final_with_music.mp4"
    sh([
        bundled_bin("ffmpeg"), "-y",
        "-i", str(video_path),
        "-i", str(music_path),
        "-filter_complex", "[1:a]volume=0.18[a1];[0:a][a1]amix=inputs=2:duration=first:dropout_transition=2[aout]",
        "-map", "0:v", "-map", "[aout]",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "160k",
        "-movflags", "+faststart",
        str(out)
    ])
    state["final"] = out
    return out


# -----------------------------
# Parsing
# -----------------------------
def parse_seconds(text: str) -> float | None:
    # numeric anywhere: "cut next 10 seconds"
    m = re.search(r"(\d+)", text)
    if m:
        return float(m.group(1))

    # word numbers
    for w in text.split():
        try:
            return float(w2n.word_to_num(w))
        except Exception:
            pass
    return None


# -----------------------------
# Command handler
# -----------------------------
def parse_and_execute(text: str):
    text = (text or "").strip().lower()
    print(f"🗣️ Heard: {text}")

    # Wake word gate
    if not text.startswith("agent r"):
        print("…ignored (no wake word)")
        return

    command_line = text.replace("agent r", "", 1).strip(" ,.!?")
    if not command_line:
        speak("Yes?")
        return

    speak("Okay.")
    commands = split_commands(command_line)

    for cmd in commands:
        cmd = cmd.strip().lower()
        print(f"➡️ Command chunk: {cmd}")

        # OPEN / LOAD allow dots/hyphens
        m = re.search(r"(open|load)\s+(file\s+)?([a-z0-9_.-]+)", cmd)
        if m:
            name = m.group(3)
            p = find_desktop_video(name)
            if not p:
                speak(f"I cannot find {name} on Desktop.")
                print(f"❌ Not found on Desktop: {name}")
                continue

            state["video"] = p
            state["cursor"] = 0.0
            state["segments"] = []
            state["final"] = None
            state["last_action"] = f"open {name}"
            state["last_output"] = str(p)

            speak(f"Loaded {name}.")
            print(f"✅ Loaded: {p}")
            continue

        # PLAY FINAL
        if "play final" in cmd or ("play" in cmd and "final" in cmd):
            if state["final"]:
                speak("Playing final.")
                sh([bundled_bin("ffplay"), "-autoexit", str(state["final"])])
            else:
                comp = concat_segments()
                speak("Playing compilation.")
                sh([bundled_bin("ffplay"), "-autoexit", str(comp)])
            continue

        # PLAY / PREVIEW
        if cmd.startswith("play") or "preview" in cmd:
            if not state["video"]:
                speak("No video loaded.")
                print("❌ No video loaded.")
                continue
            speak("Playing preview.")
            preview_from_cursor()
            continue

        # CUT
        if cmd.startswith("cut"):
            sec = parse_seconds(cmd)
            if sec is None:
                speak("How many seconds?")
                continue
            if not state["video"]:
                speak("Load a video first.")
                continue
            seg = cut_next(sec)
            speak(f"Cut {int(sec)} seconds.")
            print(f"✅ Cut segment: {seg.name} (cursor now {state['cursor']:.1f}s)")
            continue

        # ADD MUSIC
        if "add" in cmd and "music" in cmd:
            if not state["segments"]:
                speak("You have no cuts yet.")
                continue

            comp = concat_segments()
            r = subprocess.check_output([
                bundled_bin("ffprobe"),
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(comp)
            ], text=True).strip()
            duration = float(r)

            music = generate_soft_music(duration)
            out = mix_music(comp, music)

            speak("Music added.")
            print(f"✅ Final with music: {out}")
            continue

        # STOP
        if cmd in ("stop", "stop agent", "quit", "exit", "bye"):
            speak("Bye.")
            raise SystemExit

        speak("I didn't understand that command.")
        print("❓ Unknown command:", cmd)


# -----------------------------
# Mic loop (only used when no CLI args)
# -----------------------------
def mic_level_bar(rms: float, width: int = 20) -> str:
    n = int(min(1.0, rms) * width)
    return "█" * n + " " * (width - n)

def record_until_silence(
    fs: int = 16000,
    max_seconds: float = 6.0,
    silence_seconds: float = 0.9,
    threshold: float = 0.015,
) -> np.ndarray:
    q: "queue.Queue[np.ndarray]" = queue.Queue()
    frames: list[np.ndarray] = []
    silent_for = 0.0
    started = False

    def callback(indata, _frames, _time, _status):
        q.put(indata.copy())

    block = int(fs * 0.1)
    t0 = time.time()

    print("🎙️ Listening… (say: 'Agent R …')  |  Ctrl+C to stop")
    with sd.InputStream(
        samplerate=fs,
        channels=1,
        dtype="float32",
        blocksize=block,
        callback=callback
    ):
        while True:
            chunk = q.get()
            mono = chunk[:, 0]
            rms = float(np.sqrt(np.mean(mono * mono) + 1e-12))

            sys.stdout.write("\r" + "Mic: [" + mic_level_bar(rms) + f"]  rms={rms:.3f}   ")
            sys.stdout.flush()

            frames.append(mono)

            if rms > threshold:
                started = True
                silent_for = 0.0
            else:
                if started:
                    silent_for += 0.1

            if started and silent_for >= silence_seconds:
                break

            if (time.time() - t0) >= max_seconds:
                break

    sys.stdout.write("\n")
    return np.concatenate(frames, axis=0)

def record_utterance(fs: int = 16000) -> Path:
    audio = record_until_silence(fs=fs)
    wav = WORKDIR / "utterance.wav"
    raw_path = WORKDIR / "utterance.raw"
    raw_path.write_bytes((audio * 32767).astype(np.int16).tobytes())

    sh([
        bundled_bin("ffmpeg"), "-y",
        "-f", "s16le",
        "-ar", str(fs),
        "-ac", "1",
        "-i", str(raw_path),
        str(wav)
    ])
    return wav

def transcribe(wav_path: Path) -> str:
    ensure_model()
    segments, _info = model.transcribe(str(wav_path), beam_size=1)  # type: ignore
    text = " ".join(s.text.strip() for s in segments).strip()
    return text.lower()

def mic_main_loop():
    ensure_model()
    print("🎙️ Voice Agent ready. Say commands like:")
    print("  'Agent R open file test'  |  'Agent R play'")
    while True:
        wav = record_utterance()
        text = transcribe(wav).strip()
        parse_and_execute(text)


# -----------------------------
# Entry point
# -----------------------------
def entry():
    # CLI mode: run once, exit (NO MIC)
    if len(sys.argv) > 1 and not (sys.argv[1].startswith("-") and "multiprocessing" in " ".join(sys.argv)):
        cmd = " ".join(sys.argv[1:]).strip()
        print("✅ CLI MODE:", cmd)
        parse_and_execute(cmd)
        sys.exit(0)

    # No args => mic mode
    mic_main_loop()


if __name__ == "__main__":
    entry()
