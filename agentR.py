

import subprocess
from pathlib import Path

WORKDIR = Path.home() / "AgentWork"
WORKDIR.mkdir(exist_ok=True)

def sh(cmd: list[str]) -> None:
    """Run a command and stream output to the terminal."""
    subprocess.run(cmd, check=True)

def trim_video(input_path: str, start: str, duration: str, output_name: str) -> str:
    """
    Trim video using ffmpeg.
    start/duration examples: "00:00:05", "00:00:10"
    Output goes into WORKDIR.
    """
    out_path = WORKDIR / output_name

    sh([
        "ffmpeg", "-y",
        "-ss", start,
        "-i", input_path,
        "-t", duration,
        "-c", "copy",
        str(out_path),
    ])

    return str(out_path)


def export_reels_vertical(input_path: str, output_name: str = "reels_1080x1920.mp4") -> str:
    """
    Export a vertical 1080x1920 MP4 suitable for TikTok/Reels.
    - Re-encodes with H.264 + AAC for compatibility
    - Auto-crops to 9:16 and scales to 1080x1920
    - Adds padding if needed
    """
    out_path = WORKDIR / output_name

    # This filter:
    # 1) scale to cover at least 1080x1920 (keeps aspect ratio)
    # 2) crop exact 1080x1920 (center crop)
    vf = (
        "scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,"
        "format=yuv420p"
    )

    sh([
        "ffmpeg", "-y",
        "-i", input_path,
        "-vf", vf,
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "20",
        "-c:a", "aac",
        "-b:a", "160k",
        "-movflags", "+faststart",
        str(out_path),
    ])

    return str(out_path)

import argparse

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("input", nargs="?", default="/Users/abdurrashid/Desktop/test.mp4",
                        help="Path to input video")
    parser.add_argument("--start", default=None, help="Start time HH:MM:SS (for trim)")
    parser.add_argument("--duration", default=None, help="Duration HH:MM:SS (for trim)")
    parser.add_argument("--out", default=None, help="Output filename")
    parser.add_argument("--reels", action="store_true", help="Export vertical 1080x1920 for TikTok/Reels")
    args = parser.parse_args()

    print("🤖 Agent started")
    print("Workdir:", WORKDIR)

    if args.reels:
        out_name = args.out or "reels_1080x1920.mp4"
        out = export_reels_vertical(args.input, out_name)
        print("✅ Reels saved:", out)
        return

    # default: trim mode
    if not args.start or not args.duration:
        raise SystemExit("Trim mode requires --start and --duration (or use --reels).")

    out_name = args.out or "trimmed.mp4"
    out = trim_video(args.input, args.start, args.duration, out_name)
    print("✅ Trim saved:", out)

if __name__ == "__main__":
    main()

