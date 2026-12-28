#!/usr/bin/env python3
"""
Stage 3 Multi-Slice Concat -> Organic YouTube/CapCut-Standard Final Master Encode
(H.264 High, auto Level 4.1/4.2/5.1, yuv420p BT.709 TV, micro-grain, CFR, bf=2, 2s GOP,
-brand mp42, zero Lavf/Lavc/x264 SEI signatures, -60dB pink room-tone + 0.15s fade-out,
192k/320k 48kHz Stereo AAC, +faststart+write_colr, First & Last 0.5s Retention Audit).
"""
import argparse
import json
import re
import shutil
import subprocess
import time
import zipfile
from pathlib import Path


def check_first_half_second(mp4_path: Path) -> dict:
    """Verify the opening 0.5s has no black-frame intro or dead silence (retention guard)."""
    v_res = subprocess.run(
        [
            "ffmpeg", "-v", "info", "-t", "0.5", "-i", str(mp4_path),
            "-vf", "blackdetect=d=0.05:pix_th=0.10",
            "-an", "-f", "null", "-",
        ],
        capture_output=True, text=True, check=False,
    )
    has_black_start = "black_start:0" in v_res.stderr or bool(re.search(r"black_start:\s*0(\.0+)?\b", v_res.stderr))

    a_res = subprocess.run(
        [
            "ffmpeg", "-v", "info", "-t", "0.5", "-i", str(mp4_path),
            "-vn", "-af", "volumedetect",
            "-f", "null", "-",
        ],
        capture_output=True, text=True, check=False,
    )
    max_m = re.search(r"max_volume:\s*([-\d.]+)\s*dB", a_res.stderr)
    mean_m = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", a_res.stderr)
    max_db = float(max_m.group(1)) if max_m else -91.0
    mean_db = float(mean_m.group(1)) if mean_m else -91.0
    is_silent_start = max_db < -50.0

    return {
        "has_black_start": has_black_start,
        "is_silent_start": is_silent_start,
        "audio_max_db": max_db,
        "audio_mean_db": mean_db,
    }


def check_last_half_second(mp4_path: Path) -> dict:
    """Verify the closing 0.5s has no abrupt black-frame tail or audio clipping."""
    v_res = subprocess.run(
        [
            "ffmpeg", "-v", "info", "-sseof", "-0.5", "-i", str(mp4_path),
            "-vf", "blackdetect=d=0.05:pix_th=0.10",
            "-an", "-f", "null", "-",
        ],
        capture_output=True, text=True, check=False,
    )
    has_black_end = "black_start:" in v_res.stderr

    a_res = subprocess.run(
        [
            "ffmpeg", "-v", "info", "-sseof", "-0.5", "-i", str(mp4_path),
            "-vn", "-af", "volumedetect",
            "-f", "null", "-",
        ],
        capture_output=True, text=True, check=False,
    )
    max_m = re.search(r"max_volume:\s*([-\d.]+)\s*dB", a_res.stderr)
    mean_m = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", a_res.stderr)
    max_db = float(max_m.group(1)) if max_m else -91.0
    mean_db = float(mean_m.group(1)) if mean_m else -91.0
    has_audio_clipping = max_db >= -0.1

    return {
        "has_black_end": has_black_end,
        "has_audio_clipping": has_audio_clipping,
        "audio_max_db": max_db,
        "audio_mean_db": mean_db,
    }


def scan_binary_signatures(mp4_path: Path) -> dict:
    """Chunk-scan raw MP4 bytes to guarantee ZERO Lavf / Lavc / x264 / FFmpeg signatures remain."""
    needles = {k: k.encode("ascii") for k in ("Lavf", "Lavc", "x264", "FFmpeg", "ffmpeg")}
    found = {k: False for k in needles}
    overlap = b""
    with open(mp4_path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            buf = overlap + chunk
            for k, nb in needles.items():
                if not found[k] and nb in buf:
                    found[k] = True
            overlap = buf[-32:]
    return found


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

    # Build frame-locked master WAV with subtle -60dB pink room-tone floor (no -inf dB digital silence)
    # + 0.15s smooth ending fade-out while preserving 100% original main loudness (normalize=0)
    fade_dur = min(0.15, max(0.01, exact_vid_dur * 0.25))
    fade_start = max(0.0, exact_vid_dur - fade_dur)
    exact_wav = tmp / "master_exact.wav"
    audio_fc = (
        f"[0:a]apad=whole_dur={exact_vid_dur:.6f},atrim=0:{exact_vid_dur:.6f},"
        f"asetpts=PTS-STARTPTS,aformat=sample_rates=48000:channel_layouts=stereo[main];"
        f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,"
        f"atrim=0:{exact_vid_dur:.6f},asetpts=PTS-STARTPTS[rt];"
        f"[main][rt]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
        f"afade=t=out:st={fade_start:.6f}:d={fade_dur:.6f},asetpts=PTS-STARTPTS[out]"
    )
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-i", str(src_audio_p),
        "-f", "lavfi", "-i", f"anoisesrc=color=pink:sample_rate=48000:amplitude=0.001:d={exact_vid_dur:.6f}",
        "-filter_complex", audio_fc,
        "-map", "[out]",
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(exact_wav),
    ], check=True)

    vlist = tmp / "vid_concat.txt"
    vlist.write_text("\n".join(f"file '{p}'" for p in vid_paths), encoding="utf-8")

    fps = int(cfg["fps"])
    width = int(cfg["width"])
    height = int(cfg["height"])
    crf = str(cfg.get("crf", 18))
    preset = str(cfg.get("preset", "medium"))
    audio_bitrate = str(cfg.get("audio_bitrate", "192k"))
    gop = str(fps * 2)

    # Auto-select compliant H.264 level & YouTube SDR bitrate cap
    max_dim = max(width, height)
    if max_dim > 1920:
        h264_level = "5.1"
        maxrate, bufsize = "24M", "48M"
    elif fps > 30:
        h264_level = "4.2"
        maxrate, bufsize = "12M", "24M"
    else:
        h264_level = "4.1"
        maxrate, bufsize = "12M", "24M"

    out_mp4 = out_dir / cfg["out_name"]
    print(
        f"Encoding Organic YouTube/CapCut-standard master: {width}x{height}@{fps}fps | "
        f"libx264 High@{h264_level} preset={preset} CRF={crf} maxrate={maxrate} bf=2 g={gop} | "
        f"BT.709 yuv420p + micro-grain | -brand mp42 + SEI strip | AAC {audio_bitrate} 48kHz stereo...",
        flush=True,
    )
    subprocess.run([
        "ffmpeg", "-y", "-v", "warning",
        "-f", "concat", "-safe", "0", "-i", str(vlist),
        "-i", str(exact_wav),
        "-map", "0:v:0", "-map", "1:a:0",
        "-vf", "format=yuv420p,noise=alls=1:allf=t,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
        "-c:v", "libx264",
        "-profile:v", "high", "-level:v", h264_level,
        "-preset", preset, "-crf", crf,
        "-maxrate", maxrate, "-bufsize", bufsize,
        "-pix_fmt", "yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709",
        "-color_trc", "bt709", "-color_range", "tv",
        "-fps_mode", "cfr", "-r", str(fps),
        "-bf", "2", "-g", gop,
        "-bsf:v", "filter_units=remove_types=6",
        "-c:a", "aac", "-b:a", audio_bitrate, "-ar", "48000", "-ac", "2",
        "-brand", "mp42",
        "-map_metadata", "-1",
        "-metadata:s:v:0", "encoder=",
        "-metadata:s:a:0", "encoder=",
        "-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact",
        "-movflags", "+faststart+write_colr",
        "-shortest",
        str(out_mp4),
    ], check=True)

    probe = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error",
        "-show_entries", (
            "format=duration,size,bit_rate:format_tags:"
            "stream=codec_type,codec_name,profile,level,width,height,pix_fmt,"
            "color_space,color_primaries,color_transfer,color_range,"
            "has_b_frames,r_frame_rate,time_base,nb_frames:stream_tags"
        ),
        "-of", "json", str(out_mp4),
    ], text=True))
    expected_frames = sum(int(m["slice_frames"]) for m in slice_stats)
    vstream = next(s for s in probe["streams"] if s["codec_type"] == "video")
    actual_frames = int(vstream["nb_frames"])
    assert abs(actual_frames - expected_frames) <= 2, f"Master frame mismatch: {actual_frames} vs {expected_frames}"

    # Verify clean metadata + raw binary signatures (zero Lavf / Lavc / x264 / FFmpeg)
    all_tags_str = json.dumps({
        "format": probe.get("format", {}).get("tags", {}),
        "streams": [s.get("tags", {}) for s in probe.get("streams", [])],
    }).lower()
    assert "lavf" not in all_tags_str and "lavc" not in all_tags_str, f"Encoder tag leaked: {all_tags_str}"
    bin_sigs = scan_binary_signatures(out_mp4)
    assert not any(bin_sigs.values()), f"Binary signature leaked in MP4: {bin_sigs}"

    # Retention & quality checks on opening 0.5s and closing 0.5s
    open_check = check_first_half_second(out_mp4)
    end_check = check_last_half_second(out_mp4)
    if open_check["has_black_start"]:
        print("WARNING: Detected black frame(s) in first 0.5s — check scene 0 start!", flush=True)
    if open_check["is_silent_start"]:
        print(f"WARNING: First 0.5s audio is quiet/silent (max={open_check['audio_max_db']} dB)!", flush=True)
    if end_check["has_black_end"]:
        print("WARNING: Detected black frame(s) in last 0.5s — check closing scene!", flush=True)
    if end_check["has_audio_clipping"]:
        print(f"WARNING: Audio clipping detected in last 0.5s (max={end_check['audio_max_db']} dB)!", flush=True)

    merge_s = round(time.time() - t0, 2)
    avg_fps = round(sum(m["eff_fps"] for m in slice_stats) / max(1, len(slice_stats)), 2)
    slowest_s = round(max(m["total_s"] for m in slice_stats), 2)
    fastest_s = round(min(m["total_s"] for m in slice_stats), 2)

    bench = {
        "file": out_mp4.name,
        "layout": cfg.get("layout", "classic"),
        "encode_profile": f"H.264 {vstream.get('profile')}@{h264_level} (Organic YouTube/CapCut Standard)",
        "major_brand": probe.get("format", {}).get("tags", {}).get("major_brand"),
        "resolution": f"{width}x{height}",
        "fps": fps,
        "crf": int(crf),
        "preset": preset,
        "maxrate": maxrate,
        "pix_fmt": vstream.get("pix_fmt"),
        "color_space": vstream.get("color_space"),
        "color_primaries": vstream.get("color_primaries"),
        "color_transfer": vstream.get("color_transfer"),
        "color_range": vstream.get("color_range"),
        "has_b_frames": vstream.get("has_b_frames"),
        "time_base": vstream.get("time_base"),
        "organic_micro_grain": "noise=alls=1:allf=t",
        "binary_signatures_found": bin_sigs,
        "audio_source": cfg.get("audio_mode") or "100% lossless 48kHz stereo FLAC",
        "audio_master": f"{audio_bitrate} AAC 48kHz stereo (-60dB pink room-tone + {fade_dur:.2f}s fade-out)",
        "first_0_5s_check": open_check,
        "last_0_5s_check": end_check,
        "duration_s": round(float(probe["format"]["duration"]), 2),
        "size_mb": round(out_mp4.stat().st_size / 1e6, 2),
        "bitrate_mbps": round(int(probe["format"]["bit_rate"]) / 1e6, 2),
        "expected_frames": expected_frames,
        "actual_frames": actual_frames,
        "parallel_slices": len(slice_stats),
        "avg_fps_per_runner": avg_fps,
        "fastest_slice_s": fastest_s,
        "slowest_slice_s": slowest_s,
        "merge_encode_s": merge_s,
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
    print("MASTER ORGANIC YOUTUBE-STANDARD ENCODE + BENCHMARK COMPLETE:")
    print(json.dumps(bench, indent=2), flush=True)
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
