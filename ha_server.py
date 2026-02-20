from fastapi import FastAPI
from pydantic import BaseModel
from pathlib import Path
import subprocess

WORKDIR = Path.home() / "AgentWork"
WORKDIR.mkdir(exist_ok=True)

app = FastAPI()

state = {
    "video": None,
    "cursor": 0.0,
    "segments": [],
    "final": None,
}

def sh(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True)

def find_desktop_video(name: str) -> Path | None:
    desktop = Path.home() / "Desktop"
    for ext in [".mp4", ".mov", ".m4v"]:
        p = desktop / f"{name}{ext}"
        if p.exists():
            return p
    return None

def cut_next(duration_s: float) -> Path:
    start = state["cursor"]
    out = WORKDIR / f"seg_{len(state['segments'])+1:02d}.mp4"
    sh(["ffmpeg", "-y", "-ss", f"{start:.3f}", "-i", str(state["video"]),
        "-t", f"{duration_s:.3f}", "-c", "copy", str(out)])
    state["segments"].append(out)
    state["cursor"] += duration_s
    return out

def concat_segments() -> Path:
    listfile = WORKDIR / "concat_list.txt"
    listfile.write_text("\n".join([f"file '{p.as_posix()}'" for p in state["segments"]]) + "\n")
    out = WORKDIR / "cut_compilation.mp4"
    sh(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listfile), "-c", "copy", str(out)])
    return out

def generate_soft_music(duration_s: float) -> Path:
    out = WORKDIR / "bgm.wav"
    sh(["ffmpeg", "-y", "-f", "lavfi", "-i",
        f"aevalsrc=0.12*sin(2*PI*220*t)+0.08*sin(2*PI*277*t)+0.05*sin(2*PI*330*t):d={duration_s}",
        "-af", "lowpass=f=1200, aecho=0.8:0.9:60:0.2",
        str(out)])
    return out

def mix_music(video_path: Path, music_path: Path) -> Path:
    out = WORKDIR / "final_with_music.mp4"
    sh(["ffmpeg", "-y", "-i", str(video_path), "-i", str(music_path),
        "-filter_complex", "[1:a]volume=0.18[a1];[0:a][a1]amix=inputs=2:duration=first:dropout_transition=2[aout]",
        "-map", "0:v", "-map", "[aout]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
        "-movflags", "+faststart",
        str(out)])
    state["final"] = out
    return out

def ffprobe_duration(path: Path) -> float:
    s = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path)
    ], text=True).strip()
    return float(s)

class OpenReq(BaseModel):
    name: str  # e.g. "test2"

class CutReq(BaseModel):
    seconds: float

@app.get("/status")
def status():
    return {
        "video": str(state["video"]) if state["video"] else None,
        "cursor": state["cursor"],
        "segments": [p.name for p in state["segments"]],
        "final": str(state["final"]) if state["final"] else None,
        "workdir": str(WORKDIR),
    }

@app.post("/open")
def open_video(req: OpenReq):
    p = find_desktop_video(req.name)
    if not p:
        return {"ok": False, "error": f"Not found on Desktop: {req.name}.mp4/.mov/.m4v"}
    state["video"] = p
    state["cursor"] = 0.0
    state["segments"] = []
    state["final"] = None
    return {"ok": True, "video": str(p)}

@app.post("/cut")
def cut(req: CutReq):
    if not state["video"]:
        return {"ok": False, "error": "No video loaded. Call /open first."}
    seg = cut_next(req.seconds)
    return {"ok": True, "segment": str(seg), "cursor": state["cursor"]}

@app.post("/add_music")
def add_music():
    if not state["segments"]:
        return {"ok": False, "error": "No segments. Call /cut first."}
    comp = concat_segments()
    dur = ffprobe_duration(comp)
    music = generate_soft_music(dur)
    final = mix_music(comp, music)
    return {"ok": True, "final": str(final)}

@app.post("/play_final")
def play_final():
    target = state["final"] or (concat_segments() if state["segments"] else None)
    if not target:
        return {"ok": False, "error": "Nothing to play yet."}
    # non-blocking play
    subprocess.Popen(["ffplay", "-autoexit", str(target)])
    return {"ok": True, "playing": str(target)}
