#!/usr/bin/env python3
"""
Stage 2 Lossless Multi-Slice Video Concat + Zero-Generation-Loss FLAC -> 320k AAC Master Merge + Benchmark.
"""
import argparse
import json
import shutil
import subprocess
import time
import zipfile
from pathlib import Path


def main():
    t0 = time.time()
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", required=True)
    ap.add_argument("--config", required=True)
    ap.add_argument("--slices-dir", required=True)
    ap.add_argument("--out-dir", required=True)
    a = ap.parse_args()

    cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
    sdir = Path(a.slices_dir)
    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path("/tmp/cartoon_gha_merge")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True, exist_ok=True)

    ordered_slices = sorted(cfg["slices"], key=lambda s: int(s["part"]))
    vid_paths = []
    slice_stats = []
    for sl in ordered_slices:
        sid = sl["id"]
        vp = sdir / f"{sid}.mp4"
        mp = sdir / f"{sid}_meta.json"
        assert vp.exists(), f"Missing rendered slice video: {vp}"
        assert mp.exists(), f"Missing rendered slice meta: {mp}"
        meta = json.loads(mp.read_text(encoding="utf-8"))
        slice_stats.append(meta)
        vid_paths.append(vp.resolve())

    exact_vid_dur = float(slice_stats[0]["exact_vid_dur"])

    # Extract master audio (lossless FLAC or untouched MP3/M4A) and lock duration exactly to video frames
    audio_arc = cfg.get("master_audio_arc") or "audio/master_mix.flac"
    audio_ext = Path(audio_arc).suffix or ".flac"
    src_audio_p = tmp / f"master_mix{audio_ext}"
    with zipfile.ZipFile(a.pack, "r") as zf:
        if audio_arc not in zf.namelist():
            cand = [n for n in zf.namelist() if n.startswith("audio/master_mix.")]
            assert cand, f"Missing master audio in pack.zip (expected {audio_arc})"
            audio_arc = cand[0]
            src_audio_p = tmp / Path(audio_arc).name
        src_audio_p.write_bytes(zf.read(audio_arc))

    exact_wav = tmp / "master_exact.wav"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-i", str(src_audio_p),
        "-af", f"apad=whole_dur={exact_vid_dur:.6f},atrim=0:{exact_vid_dur:.6f},asetpts=PTS-STARTPTS",
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(exact_wav),
    ], check=True)

    vlist = tmp / "vid_concat.txt"
    vlist.write_text("\n".join(f"file '{p}'" for p in vid_paths), encoding="utf-8")

    out_mp4 = out_dir / cfg["out_name"]
    subprocess.run([
        "ffmpeg", "-y", "-v", "warning",
        "-fflags", "+genpts", "-f", "concat", "-safe", "0", "-i", str(vlist),
        "-i", str(exact_wav),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "copy", "-video_track_timescale", "60000",
        "-c:a", "aac", "-b:a", "320k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart", "-shortest", str(out_mp4),
    ], check=True)

    probe = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration,size,bit_rate:stream=codec_type,codec_name,width,height,r_frame_rate,nb_frames",
        "-of", "json", str(out_mp4),
    ], text=True))
    expected_frames = sum(int(m["slice_frames"]) for m in slice_stats)
    vstream = next(s for s in probe["streams"] if s["codec_type"] == "video")
    actual_frames = int(vstream["nb_frames"])
    assert abs(actual_frames - expected_frames) <= 2, f"Master frame mismatch: {actual_frames} vs {expected_frames}"

    merge_s = round(time.time() - t0, 2)
    avg_fps = round(sum(m["eff_fps"] for m in slice_stats) / max(1, len(slice_stats)), 2)
    slowest_s = round(max(m["total_s"] for m in slice_stats), 2)
    fastest_s = round(min(m["total_s"] for m in slice_stats), 2)

    bench = {
        "file": out_mp4.name,
        "layout": cfg.get("layout", "classic"),
        "resolution": f"{cfg['width']}x{cfg['height']}",
        "fps": cfg["fps"],
        "crf": cfg["crf"],
        "preset": cfg["preset"],
        "audio_source": cfg.get("audio_mode") or "100% lossless 48kHz stereo FLAC",
        "audio_master": "320k AAC 48kHz stereo (single-generation)",
        "duration_s": round(float(probe["format"]["duration"]), 2),
        "size_mb": round(out_mp4.stat().st_size / 1e6, 2),
        "bitrate_mbps": round(int(probe["format"]["bit_rate"]) / 1e6, 2),
        "expected_frames": expected_frames,
        "actual_frames": actual_frames,
        "parallel_slices": len(slice_stats),
        "avg_fps_per_runner": avg_fps,
        "fastest_slice_s": fastest_s,
        "slowest_slice_s": slowest_s,
        "merge_s": merge_s,
        "slices": [
            {
                "id": m["slice_id"], "frames": m["slice_frames"], "eff_fps": m["eff_fps"],
                "launch_s": m["launch_s"], "load_s": m["load_s"], "render_s": m["render_s"],
                "total_s": m["total_s"], "size_mb": m["size_mb"], "engine": m["browser_engine"],
            }
            for m in slice_stats
        ],
    }
    (out_dir / "render_benchmark.json").write_text(json.dumps(bench, indent=2), encoding="utf-8")
    print("MASTER MERGE + BENCHMARK COMPLETE:")
    print(json.dumps(bench, indent=2), flush=True)
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
