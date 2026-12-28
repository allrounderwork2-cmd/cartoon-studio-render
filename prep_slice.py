#!/usr/bin/env python3
"""Unpack pack.zip for a render slice, strip <audio> overhead for render mode, and write slice_info.json."""
import argparse
import json
import math
import re
import shutil
import zipfile
from pathlib import Path


def strip_audio_for_render(html_text: str) -> str:
    """
    Remove real <audio> media loading in headless render mode without breaking JS `document.getElementById(...)`.
    Replaces `<audio ...>...</audio>` with a harmless hidden stub and neutralizes `audio.src = ...`.
    """
    def _stub(m):
        id_m = re.search(r"id=[\"'][^\"']+[\"']", m.group(1))
        id_attr = id_m.group(0) if id_m else ""
        return f'<span {id_attr} style="display:none"></span>'

    html_text = re.sub(r'<audio\b([^>]*)>.*?</audio>', _stub, html_text, flags=re.I | re.S)
    html_text = re.sub(r'\baudio\.src\s*=\s*[^;\n]+;', '/* audio stripped for headless render */', html_text)
    return html_text


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", required=True)
    ap.add_argument("--config", required=True)
    ap.add_argument("--part", type=int, required=True)
    ap.add_argument("--total-parts", type=int, required=True)
    ap.add_argument("--slice-id", required=True)
    ap.add_argument("--visemes", default="")
    ap.add_argument("--work-dir", required=True)
    a = ap.parse_args()

    cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
    work = Path(a.work_dir)
    if work.exists():
        shutil.rmtree(work)
    site_dir = work / "site"
    site_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(a.pack, "r") as zf:
        for name in zf.namelist():
            if name.startswith("audio/"):
                continue  # Slice runners do NOT need audio files!
            dest = site_dir / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zf.read(name))

    # Overlay freshly generated Rhubarb visemes.json from prepare job if present
    if a.visemes and Path(a.visemes).exists():
        shutil.copy2(a.visemes, site_dir / "visemes.json")

    html_p = site_dir / cfg["html_rel"]
    assert html_p.exists(), f"Missing HTML inside pack: {cfg['html_rel']}"
    cleaned_html = strip_audio_for_render(html_p.read_text(encoding="utf-8"))
    html_p.write_text(cleaned_html, encoding="utf-8")

    fps = int(cfg["fps"])
    dur = float(cfg["duration"])
    total_frames = int(math.ceil(dur * fps))
    base = total_frames // a.total_parts
    rem = total_frames % a.total_parts
    start_frame = a.part * base + min(a.part, rem)
    slice_frames = base + (1 if a.part < rem else 0)
    end_frame = start_frame + slice_frames

    info = {
        "slice_id": a.slice_id,
        "part": a.part,
        "total_parts": a.total_parts,
        "layout": cfg.get("layout", "classic"),
        "needs_webgl": bool(cfg.get("needs_webgl", False)),
        "fps": fps,
        "width": int(cfg["width"]),
        "height": int(cfg["height"]),
        "meta_dur": dur,
        "exact_vid_dur": round(total_frames / fps, 6),
        "total_frames": total_frames,
        "start_frame": start_frame,
        "end_frame": end_frame,
        "slice_frames": slice_frames,
        "site_dir": str(site_dir.resolve()),
        "html_rel": cfg["html_rel"],
    }
    (work / "slice_info.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    print(f"Prepared {a.slice_id} ({info['layout']}): frames [{start_frame}..{end_frame}) = {slice_frames}f / {total_frames}f @ {fps}fps ({cfg['width']}x{cfg['height']})", flush=True)


if __name__ == "__main__":
    main()
