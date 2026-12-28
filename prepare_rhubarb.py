#!/usr/bin/env python3
"""Run Rhubarb Lip-Sync ONCE in the prepare job from audio/voice_rhubarb.flac inside pack.zip."""
import argparse
import json
import math
import shutil
import subprocess
import zipfile
from pathlib import Path

FPS = 30


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    out_p = Path(a.out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path("/tmp/rhubarb_prep")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(a.pack, "r") as zf:
        names = set(zf.namelist())
        timing = json.loads(zf.read("timing.json").decode("utf-8"))
        if "visemes.json" in names:
            out_p.write_bytes(zf.read("visemes.json"))
            print("Using pre-bundled visemes.json from pack.zip")
            return
        if "audio/voice_rhubarb.flac" not in names or not shutil.which("rhubarb"):
            if "mouth_env.json" in names:
                env = json.loads(zf.read("mouth_env.json").decode("utf-8"))
                vis = ["X" if v < 0.08 else ("B" if v < 0.25 else ("C" if v < 0.50 else ("D" if v < 0.75 else "E"))) for v in env]
                out_p.write_text(json.dumps(vis), encoding="utf-8")
                print(f"Mapped {len(vis)} viseme frames from mouth_env.json")
            return
        vflac = tmp / "voice.flac"
        vflac.write_bytes(zf.read("audio/voice_rhubarb.flac"))

    vwav = tmp / "voice.wav"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(vflac), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(vwav)], check=True)
    res = subprocess.run(["rhubarb", "-f", "json", "-r", "phonetic", str(vwav)], capture_output=True, text=True, check=True)
    cues = json.loads(res.stdout).get("mouthCues", [])

    total_frames = int(math.ceil(float(timing["total_duration"]) * FPS))
    visemes = ["X"] * total_frames
    for cue in cues:
        s_f = max(0, int(cue["start"] * FPS))
        e_f = min(total_frames, int(math.ceil(cue["end"] * FPS)))
        val = cue["value"]
        for f in range(s_f, e_f):
            visemes[f] = val

    out_p.write_text(json.dumps(visemes), encoding="utf-8")
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"Generated {len(visemes)} Rhubarb Lip-Sync viseme frames -> {out_p}")


if __name__ == "__main__":
    main()
