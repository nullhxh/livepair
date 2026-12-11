#!/usr/bin/env python3
"""
live_photo.py - turn a stretch of any video into an iPhone Live Photo that the
iOS 17+ Lock Screen accepts as a moving wallpaper (no "Motion Not Available").

Output: NAME.JPG (or .HEIC) + NAME.MOV, a matched pair, plus optional NAME.zip.

What it writes (all byte-level, no Apple tools needed):
  Photo  : Exif MakerNote "Apple iOS", tag 17 = ContentIdentifier (UUID)
  Movie  : 8-bit HEVC (hvc1), long side <= 1920, <= 5 s, constant fps, no B-frames
           moov/meta  com.apple.quicktime.content.identifier = same UUID
           timed metadata track 1 (mebx): com.apple.quicktime.live-photo-info,
             one 144-byte camera record per video frame
           timed metadata track 2 (mebx): com.apple.quicktime.still-image-time (-1)
             + com.apple.quicktime.live-photo-still-image-transform (identity),
             one sample at the key frame, timescale 600, never before 0.5 s
           both metadata tracks point to the video track with tref/cdsc

Needs: python3 >= 3.9, ffmpeg + ffprobe built with libx265 (zscale for HDR input).
Optional: pillow + pillow-heif for --heic.

Third-party notice: the live-photo-info layout and the camera reference values
(_CAMERA_SETUP, _CAMERA_INFO) were measured on a real iPhone by LivePaper
(github.com/Yuyang16Z/LivePaper, MIT, (c) 2026 Yuyang Zeng) and written down by
Glitter Live (github.com/BuddhaNag12/glitter-live, MIT, (c) 2026 Buddha Nag), as
reproduced in enliven (github.com/wajenaqv/enliven). MIT License: Permission is
hereby granted, free of charge, to any person obtaining a copy of this software
and associated documentation files, to deal in the Software without restriction;
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.
"""

import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import uuid
import zipfile

_MAX_SECONDS = 3.0
_MAX_SIDE = 1920
_MIN_KEY_SECONDS = 0.5
_TIMESCALE = 600

_KEY_CONTENT_ID = "com.apple.quicktime.content.identifier"
_KEY_INFO = "com.apple.quicktime.live-photo-info"
_KEY_INFO_TYPE = "com.apple.quicktime.com.apple.quicktime.live-photo-info"
_KEY_STILL_TIME = "com.apple.quicktime.still-image-time"
_KEY_STILL_TRANSFORM = "com.apple.quicktime.live-photo-still-image-transform"

_TYPE_RAW = 0x00
_TYPE_INT8 = 0x41
_TYPE_FLOAT64_MATRIX = 0x53

_CAMERA_SIZE = (1920, 1440)

_CAMERA_SETUP = bytes.fromhex(
    "62706c6973743030d301020304050c5f10214c69766550686f746f4d65746164"
    "61746153657475704461746156657273696f6e5d53797374656d56657273696f"
    "6e5f10114672616d65776f726b56657273696f6e731001d3060708090a0b5f10"
    "1350726f647563744275696c6456657273696f6e5b50726f647563744e616d65"
    "5e50726f6475637456657273696f6e583231413532373768596950686f6e6520"
    "4f535431372e30d40d0e0f10111213145a436f72654d6f74696f6e5d434d4361"
    "7074757265436f72655e483130495350536572766963657359436f72654d6564"
    "696158323836382e302e32573434362e352e335432302e325e333034352e3639"
    "2e322e31312e340008000f0033004100550057005e00740080008f009800a200"
    "a700b000bb00c900d800e200eb00f300f8000000000000020100000000000000"
    "1500000000000000000000000000000107"
)

_CAMERA_INFO = bytes.fromhex(
    "03000000bdc36d3ce3b5eb6d800000007b80ad425a2d64410a08cb3e7feea6bd"
    "79e9f63f000080400400ff000000000000000000000000000000000000000000"
    "07000000525e873ee66e52bf1b2a6ac4d37862bf761ed23dde3f8ec313f52f39"
    "b2f04439ff309dbf1a17f1ed1b070000206796ed1b0700000000000000000000"
    "0000000000000000"
)


class _Fail(Exception):
    pass


# ---------------------------------------------------------------- helpers

def _00001_run(cmd):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise _Fail("command failed: " + " ".join(cmd) + "\n" + p.stderr.decode(errors="replace")[-2000:])
    return p.stdout


def _00002_parse_time(text):
    parts = [float(x) for x in str(text).strip().split(":")]
    seconds = 0.0
    for part in parts:
        seconds = seconds * 60 + part
    return seconds


def _00003_even(value):
    return max(2, int(value) // 2 * 2)


def _00004_check_tools():
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            raise _Fail(tool + " not found on PATH")
    encoders = _00001_run(["ffmpeg", "-hide_banner", "-encoders"]).decode()
    if "libx265" not in encoders:
        raise _Fail("your ffmpeg has no libx265 encoder (the Lock Screen needs HEVC)")


_BITEXACT = ["-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact"]


def _00005_strip_video(src, dst, video_only):
    maps = ["-map", "0:v:0"] if video_only else ["-map", "0:v?", "-map", "0:a?", "-map", "0:s?"]
    base = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src] + maps + [
        "-c", "copy", "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_metadata:c", "-1",
        "-map_chapters", "-1", "-metadata", "creation_time=", "-metadata:s", "handler_name=",
    ] + _BITEXACT
    try:
        _00001_run(base + [dst])
        return dst
    except _Fail:
        fallback = os.path.splitext(dst)[0] + ".mkv"
        if fallback == dst:
            raise
        _00001_run(base + [fallback])
        return fallback


def _00006_list_metadata(path):
    out = _00001_run(["ffprobe", "-v", "error", "-show_entries",
                      "format_tags:stream_tags:chapters", "-of", "json", path])
    info = json.loads(out)
    found = dict(info.get("format", {}).get("tags", {}))
    for i, stream in enumerate(info.get("streams", [])):
        for k, v in stream.get("tags", {}).items():
            found["stream%d:%s" % (i, k)] = v
    if info.get("chapters"):
        found["chapters"] = str(len(info["chapters"]))
    return found


# ---------------------------------------------------------------- probing

def _00010_probe(path):
    out = _00001_run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_streams", "-show_format", "-of", "json", path,
    ])
    info = json.loads(out)
    if not info.get("streams"):
        raise _Fail(path + " has no video stream")
    stream = info["streams"][0]
    width, height = int(stream["width"]), int(stream["height"])
    rotation = 0
    for side in stream.get("side_data_list", []) or []:
        if "rotation" in side:
            rotation = int(round(float(side["rotation"])))
    if "rotate" in stream.get("tags", {}):
        rotation = int(stream["tags"]["rotate"])
    if abs(rotation) % 180 == 90:
        width, height = height, width
    duration = float(stream.get("duration") or info["format"].get("duration") or 0)
    transfer = stream.get("color_transfer", "")
    return {
        "width": width,
        "height": height,
        "duration": duration,
        "hdr": transfer in ("arib-std-b67", "smpte2084"),
    }


# ---------------------------------------------------------------- planning

def _00020_plan(source, start, length, key, fps, fill, speed=1.0):
    if 600 % fps != 0:
        raise _Fail("--fps must divide 600 (24, 25, 30, 50, 60 ...)")
    if start < 0 or (source["duration"] and start >= source["duration"]):
        raise _Fail("start %.2f s is outside the video (%.2f s long)" % (start, source["duration"]))
    if speed <= 0:
        raise _Fail("--speed must be above 0")
    available = (source["duration"] - start) / speed if source["duration"] else length
    if length > _MAX_SECONDS + 1e-6:
        raise _Fail("the Lock Screen plays at most %.0f s; use --length <= 3" % _MAX_SECONDS)
    if length > available + 1e-3:
        length = available
        print("note: clip shortened to %.2f s (end of video)" % length)
    frames = int(round(length * fps))
    if frames < int(_MIN_KEY_SECONDS * fps) + 2:
        raise _Fail("the clip is too short: give it at least about 0.6 s")

    if key is None:
        key_frame = frames // 2
    else:
        key_frame = int(round(key * fps))
    lowest = int(round(_MIN_KEY_SECONDS * fps))
    key_frame = max(lowest, min(key_frame, frames - 1))
    if key is not None and abs(key_frame / fps - key) > 0.5 / fps:
        print("note: key photo moved to %.3f s (not in the first 0.5 s, not past the end)" % (key_frame / fps))

    src_w, src_h = source["width"], source["height"]
    if fill:
        out_w, out_h = fill
        aspect = out_w / out_h
        crop_w = min(src_w, src_h * aspect)
        crop_h = crop_w / aspect
        crop_w, crop_h = _00003_even(crop_w), _00003_even(crop_h)
        if max(out_w, out_h) > _MAX_SIDE:
            raise _Fail("--fill: long side must be <= 1920 (try 1080x1920)")
        out_w, out_h = _00003_even(out_w), _00003_even(out_h)
    else:
        crop_w, crop_h = _00003_even(src_w), _00003_even(src_h)
        scale = min(1.0, _MAX_SIDE / max(crop_w, crop_h))
        out_w, out_h = _00003_even(crop_w * scale), _00003_even(crop_h * scale)
    crop_x, crop_y = (src_w - crop_w) // 2, (src_h - crop_h) // 2

    if crop_w >= out_w:
        still_w, still_h = crop_w, crop_h
    else:
        still_w, still_h = out_w, out_h

    return {
        "start": start, "length": frames / fps, "frames": frames, "fps": fps,
        "key_frame": key_frame, "ticks_per_frame": _TIMESCALE // fps,
        "crop": (crop_w, crop_h, crop_x, crop_y),
        "video_size": (out_w, out_h), "still_size": (still_w, still_h),
        "hdr": source["hdr"],
        "speed": speed,
    }


def _00021_filter_chain(plan, size):
    chain = []
    if plan["hdr"]:
        chain.append("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
                     "tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv")
    crop_w, crop_h, crop_x, crop_y = plan["crop"]
    chain.append("crop=%d:%d:%d:%d" % (crop_w, crop_h, crop_x, crop_y))
    if plan.get("speed", 1.0) != 1.0:
        chain.append("setpts=(PTS-STARTPTS)/%.6f" % plan["speed"])
    chain.append("fps=%d" % plan["fps"])
    chain.append("setpts=PTS-STARTPTS")
    chain.append("scale=%d:%d:flags=lanczos:out_color_matrix=bt709:out_range=tv" % size)
    chain.append("setsar=1")
    return ",".join(chain)


# ---------------------------------------------------------------- encoding

def _00030_encode_movie(src, plan, dst):
    keyint = plan["fps"]
    _00001_run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-ss", "%.6f" % plan["start"], "-i", src,
    ] + (["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"] if plan.get("audio") else []) + [
        "-map", "0:v:0", "-sn", "-dn",
    ] + (["-map", "1:a:0", "-c:a", "aac", "-b:a", "64k", "-shortest"]
         if plan.get("audio") else ["-an"]) + [
        "-vf", _00021_filter_chain(plan, plan["video_size"]) + ",format=yuv420p",
        "-frames:v", str(plan["frames"]),
        "-c:v", "libx265", "-preset", "slow", "-crf", "16",
        "-profile:v", "main", "-pix_fmt", "yuv420p", "-tag:v", "hvc1",
        "-x265-params", "bframes=0:keyint=%d:min-keyint=%d:scenecut=0:open-gop=0:"
                        "colorprim=bt709:transfer=bt709:colormatrix=bt709:range=limited:"
                        "info=0:log-level=error" % (keyint, keyint),
        "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
        "-map_metadata", "-1", "-map_chapters", "-1", "-metadata:s:v", "handler_name=",
    ] + _BITEXACT + [
        "-use_editlist", "0",
        "-video_track_timescale", str(_TIMESCALE), "-movie_timescale", str(_TIMESCALE),
        "-f", "mov", dst,
    ])


def _00031_extract_still(src, plan, dst):
    chain = _00021_filter_chain(plan, plan["still_size"])
    chain += ",select=eq(n\\,%d)" % plan["key_frame"]
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-ss", "%.6f" % plan["start"], "-i", src,
        "-map", "0:v:0", "-an", "-vf", chain,
        "-frames:v", "1", "-fps_mode", "passthrough", "-map_metadata", "-1",
    ] + _BITEXACT
    if dst.lower().endswith(".png"):
        cmd += ["-pix_fmt", "rgb24", dst]
    else:
        cmd += ["-q:v", "1", "-qmin", "1", "-pix_fmt", "yuvj444p", "-f", "image2", dst]
    _00001_run(cmd)
    if not os.path.exists(dst) or os.path.getsize(dst) == 0:
        raise _Fail("could not extract the key frame")


# ---------------------------------------------------------------- QuickTime boxes

def _00040_box(kind, payload):
    if isinstance(kind, int):
        head = struct.pack(">II", 8 + len(payload), kind)
    else:
        head = struct.pack(">I", 8 + len(payload)) + kind.encode("latin-1")
    return head + payload


def _00041_full(kind, version, flags, payload):
    return _00040_box(kind, struct.pack(">I", (version << 24) | flags) + payload)


def _00042_pascal(text):
    raw = text.encode()
    return bytes([len(raw)]) + raw


def _00043_read_boxes(data, start, end):
    boxes = []
    pos = start
    while pos + 8 <= end:
        size, kind = struct.unpack(">I4s", data[pos:pos + 8])
        header = 8
        if size == 1:
            size = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            raise _Fail("broken box at offset %d" % pos)
        boxes.append((kind.decode("latin-1"), pos, pos + header, pos + size))
        pos += size
    return boxes


def _00044_find(data, boxes, kind):
    for box in boxes:
        if box[0] == kind:
            return box
    return None


def _00045_key_entry(local_id, key, *extra):
    body = _00040_box("keyd", b"mdta" + key.encode()) + b"".join(extra)
    return _00040_box(local_id, body)


def _00046_well_known(type_id):
    return _00040_box("dtyp", struct.pack(">II", 0, type_id))


def _00047_mebx(keys_payload):
    return _00040_box("mebx", b"\x00" * 6 + struct.pack(">H", 1) + _00040_box("keys", keys_payload))


def _00048_info_description():
    setup = _00040_box("cfgv", _CAMERA_SETUP) + _00040_box("dims", struct.pack(">II", *_CAMERA_SIZE))
    entry = _00045_key_entry(
        1, _KEY_INFO,
        _00040_box("dtyp", struct.pack(">I", 1) + _KEY_INFO_TYPE.encode()),
        _00040_box("setu", setup),
        _00040_box("ctps", _00046_well_known(_TYPE_RAW)),
    )
    return _00047_mebx(entry)


def _00049_still_description():
    return _00047_mebx(
        _00045_key_entry(1, _KEY_STILL_TIME, _00046_well_known(_TYPE_INT8))
        + _00045_key_entry(2, _KEY_STILL_TRANSFORM, _00046_well_known(_TYPE_FLOAT64_MATRIX))
    )


def _00050_info_sample():
    return _00040_box(1, _CAMERA_INFO)


def _00051_still_sample():
    identity = struct.pack(">9d", 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    return _00040_box(1, b"\xff") + _00040_box(2, identity)


def _00052_metadata_track(track_id, video_track_id, duration, media_duration, description,
                          sample_count, sample_size, sample_delta, chunk_offset, edits):
    matrix = struct.pack(">9I", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)
    tkhd = _00041_full("tkhd", 0, 0x0F, struct.pack(
        ">IIIII", 0, 0, track_id, 0, duration) + b"\x00" * 8 + struct.pack(">hhhH", 0, 0, 0, 0)
        + matrix + struct.pack(">II", 0, 0))
    tref = _00040_box("tref", _00040_box("cdsc", struct.pack(">I", video_track_id)))
    edts = b""
    if edits:
        rows = b"".join(struct.pack(">IiI", d, t, 0x00010000) for d, t in edits)
        edts = _00040_box("edts", _00041_full("elst", 0, 0, struct.pack(">I", len(edits)) + rows))
    mdhd = _00041_full("mdhd", 0, 0, struct.pack(">IIIIHH", 0, 0, _TIMESCALE, media_duration, 0x55C4, 0))
    hdlr = _00041_full("hdlr", 0, 0, b"mhlr" + b"meta" + b"\x00" * 12 + _00042_pascal("Core Media Metadata"))
    gmhd = _00040_box("gmhd", _00041_full("gmin", 0, 0, struct.pack(">HHHHhH", 0x40, 0x8000, 0x8000, 0x8000, 0, 0)))
    dhlr = _00041_full("hdlr", 0, 0, b"dhlr" + b"alis" + b"\x00" * 12 + _00042_pascal("Core Media Data Handler"))
    dinf = _00040_box("dinf", _00041_full("dref", 0, 0, struct.pack(">I", 1) + _00041_full("alis", 0, 1, b"")))
    stbl = _00040_box("stbl", b"".join([
        _00041_full("stsd", 0, 0, struct.pack(">I", 1) + description),
        _00041_full("stts", 0, 0, struct.pack(">III", 1, sample_count, sample_delta)),
        _00041_full("stsc", 0, 0, struct.pack(">IIII", 1, 1, sample_count, 1)),
        _00041_full("stsz", 0, 0, struct.pack(">II", sample_size, sample_count)),
        _00041_full("stco", 0, 0, struct.pack(">II", 1, chunk_offset)),
    ]))
    minf = _00040_box("minf", gmhd + dhlr + dinf + stbl)
    mdia = _00040_box("mdia", mdhd + hdlr + minf)
    return _00040_box("trak", tkhd + tref + edts + mdia)


def _00053_movie_meta(content_id):
    hdlr = _00041_full("hdlr", 0, 0, b"\x00" * 4 + b"mdta" + b"\x00" * 12 + b"\x00")
    keys = _00041_full("keys", 0, 0, struct.pack(">I", 1) + _00040_box("mdta", _KEY_CONTENT_ID.encode()))
    data = _00040_box("data", struct.pack(">II", 1, 0) + content_id.encode())
    ilst = _00040_box("ilst", _00040_box(1, data))
    return _00040_box("meta", hdlr + keys + ilst)


def _00054_tkhd_track_id(data, trak):
    tkhd = _00044_find(data, _00043_read_boxes(data, trak[2], trak[3]), "tkhd")
    version = data[tkhd[2]]
    offset = tkhd[2] + (20 if version == 1 else 12)
    return struct.unpack(">I", data[offset:offset + 4])[0]


def _00055_handler(data, trak):
    mdia = _00044_find(data, _00043_read_boxes(data, trak[2], trak[3]), "mdia")
    hdlr = _00044_find(data, _00043_read_boxes(data, mdia[2], mdia[3]), "hdlr")
    return data[hdlr[2] + 8:hdlr[2] + 12].decode("latin-1")


def _00056_video_sample_count(data, trak):
    node = trak
    for kind in ("mdia", "minf", "stbl", "stsz"):
        node = _00044_find(data, _00043_read_boxes(data, node[2], node[3]), kind)
    return struct.unpack(">I", data[node[2] + 8:node[2] + 12])[0]


def _00058_chunk_offset_boxes(data, moov):
    found = []
    for trak in _00043_read_boxes(data, moov[2], moov[3]):
        if trak[0] != "trak":
            continue
        node = trak
        for kind in ("mdia", "minf", "stbl"):
            node = _00044_find(data, _00043_read_boxes(data, node[2], node[3]), kind)
            if node is None:
                break
        if node is None:
            continue
        for box in _00043_read_boxes(data, node[2], node[3]):
            if box[0] in ("stco", "co64"):
                found.append(box)
    return found


def _00059_scrub_trak(data, trak):
    tboxes = _00043_read_boxes(data, trak[2], trak[3])
    for udta in [b for b in tboxes if b[0] == "udta"]:
        data[udta[2]:udta[3]] = _00040_box("free", b"\x00" * (udta[3] - udta[2] - 8))
    mdia = _00044_find(data, tboxes, "mdia")
    mboxes = _00043_read_boxes(data, mdia[2], mdia[3])
    minf = _00044_find(data, mboxes, "minf")
    hdlrs = [b for b in mboxes if b[0] == "hdlr"]
    hdlrs += [b for b in _00043_read_boxes(data, minf[2], minf[3]) if b[0] == "hdlr"]
    for hdlr in hdlrs:
        name_at = hdlr[2] + 24
        data[name_at:hdlr[3]] = b"\x00" * (hdlr[3] - name_at)
    stbl = _00044_find(data, _00043_read_boxes(data, minf[2], minf[3]), "stbl")
    stsd = _00044_find(data, _00043_read_boxes(data, stbl[2], stbl[3]), "stsd")
    for entry in _00043_read_boxes(data, stsd[2] + 8, stsd[3]):
        if entry[0] in ("hvc1", "hev1", "avc1"):
            data[entry[2] + 12:entry[2] + 16] = b"\x00" * 4
            data[entry[2] + 42:entry[2] + 74] = b"\x00" * 32


def _00057_add_live_metadata(path, content_id, plan):
    with open(path, "rb") as fh:
        data = fh.read()
    top = _00043_read_boxes(data, 0, len(data))
    moov = _00044_find(data, top, "moov")
    if moov is None:
        raise _Fail("no moov box in the encoded movie")
    moov_size = moov[3] - moov[1]
    data = bytearray(data)
    for stco in _00058_chunk_offset_boxes(data, moov):
        kind, _, body, _ = stco
        count = struct.unpack(">I", data[body + 4:body + 8])[0]
        width = 8 if kind == "co64" else 4
        fmt = ">Q" if width == 8 else ">I"
        for i in range(count):
            at = body + 8 + i * width
            value = struct.unpack(fmt, data[at:at + width])[0]
            if value >= moov[3]:
                data[at:at + width] = struct.pack(fmt, value - moov_size)
    for trak in _00043_read_boxes(data, moov[2], moov[3]):
        if trak[0] == "trak":
            _00059_scrub_trak(data, trak)
    data = bytes(data)

    children = _00043_read_boxes(data, moov[2], moov[3])
    mvhd = _00044_find(data, children, "mvhd")
    traks = [c for c in children if c[0] == "trak"]
    video = [t for t in traks if _00055_handler(data, t) == "vide"]
    if len(video) != 1:
        raise _Fail("expected exactly one video track")
    video_id = _00054_tkhd_track_id(data, video[0])
    frames = _00056_video_sample_count(data, video[0])

    mv = bytearray(data[mvhd[1]:mvhd[3]])
    version = mv[8]
    ts_off = 8 + (20 if version == 1 else 12)
    if struct.unpack(">I", mv[ts_off:ts_off + 4])[0] != _TIMESCALE:
        raise _Fail("movie timescale is not 600 (is your ffmpeg too old for -movie_timescale?)")
    next_off = len(mv) - 4
    next_id = struct.unpack(">I", mv[next_off:next_off + 4])[0]
    info_id, still_id = next_id, next_id + 1
    mv[next_off:next_off + 4] = struct.pack(">I", next_id + 2)

    info_bytes = _00050_info_sample() * frames
    still_bytes = _00051_still_sample()
    prefix = data[:moov[1]] + data[moov[3]:]
    mdat_payload = info_bytes + still_bytes
    mdat = _00040_box("mdat", mdat_payload)
    info_offset = len(prefix) + 8
    still_offset = info_offset + len(info_bytes)
    if still_offset + len(still_bytes) >= 2 ** 32:
        raise _Fail("movie too large")

    tpf = plan["ticks_per_frame"]
    key_ticks = plan["key_frame"] * tpf
    info_trak = _00052_metadata_track(
        info_id, video_id, frames * tpf, frames * tpf, _00048_info_description(),
        frames, len(_00050_info_sample()), tpf, info_offset, None)
    still_trak = _00052_metadata_track(
        still_id, video_id, key_ticks + 1, 1, _00049_still_description(),
        1, len(still_bytes), 1, still_offset, [(key_ticks, -1), (1, 0)])

    kept = []
    for child in children:
        if child[0] == "mvhd":
            kept.append(bytes(mv))
        elif child[0] == "meta":
            continue
        else:
            kept.append(data[child[1]:child[3]])
    new_moov = _00040_box("moov", b"".join(kept) + info_trak + still_trak + _00053_movie_meta(content_id))

    tmp = path + ".part"
    with open(tmp, "wb") as fh:
        fh.write(prefix)
        fh.write(mdat)
        fh.write(new_moov)
    os.replace(tmp, path)
    return frames


# ---------------------------------------------------------------- photo metadata

def _00060_apple_makernote(content_id):
    value = content_id.encode() + b"\x00"
    header = b"Apple iOS\x00" + b"\x00\x01" + b"MM"
    ifd_size = 2 + 12 + 4
    value_offset = len(header) + ifd_size
    entry = struct.pack(">HHII", 0x0011, 2, len(value), value_offset)
    return header + struct.pack(">H", 1) + entry + struct.pack(">I", 0) + value


def _00061_exif_tiff(content_id, width, height):
    maker = _00060_apple_makernote(content_id)
    make = b"Apple\x00"
    ifd0_offset = 8
    ifd0_size = 2 + 2 * 12 + 4
    exif_offset = ifd0_offset + ifd0_size
    exif_size = 2 + 12 + 4
    make_offset = exif_offset + exif_size
    maker_offset = make_offset + len(make)

    tiff = b"MM\x00\x2a" + struct.pack(">I", ifd0_offset)
    tiff += struct.pack(">H", 2)
    tiff += struct.pack(">HHII", 0x010F, 2, len(make), make_offset)
    tiff += struct.pack(">HHII", 0x8769, 4, 1, exif_offset)
    tiff += struct.pack(">I", 0)
    tiff += struct.pack(">H", 1)
    tiff += struct.pack(">HHII", 0x927C, 7, len(maker), maker_offset)
    tiff += struct.pack(">I", 0)
    tiff += make + maker
    return tiff


def _00062_write_jpeg(src_jpeg, dst, content_id, size):
    with open(src_jpeg, "rb") as fh:
        jpg = fh.read()
    if jpg[:2] != b"\xff\xd8":
        raise _Fail("extracted still is not a JPEG")
    pos = 2
    kept = b""
    while True:
        if pos + 4 > len(jpg) or jpg[pos] != 0xFF:
            raise _Fail("unexpected JPEG layout")
        marker = jpg[pos + 1]
        if marker == 0xDA:
            break
        seg_len = struct.unpack(">H", jpg[pos + 2:pos + 4])[0]
        if not (0xE0 <= marker <= 0xEF or marker == 0xFE):
            kept += jpg[pos:pos + 2 + seg_len]
        pos += 2 + seg_len
    jfif = b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    exif = b"Exif\x00\x00" + _00061_exif_tiff(content_id, *size)
    if len(exif) + 2 > 0xFFFF:
        raise _Fail("exif block too large")
    app1 = b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif
    with open(dst, "wb") as fh:
        fh.write(b"\xff\xd8" + jfif + app1 + kept + jpg[pos:])


def _00063_write_heic(src_png, dst, content_id, size):
    try:
        from PIL import Image
        import pillow_heif
    except ImportError:
        raise _Fail("--heic needs: pip install pillow pillow-heif")
    pillow_heif.register_heif_opener()
    exif = b"Exif\x00\x00" + _00061_exif_tiff(content_id, *size)
    with Image.open(src_png) as img:
        img.convert("RGB").save(dst, format="HEIF", quality=92, exif=exif)


# ---------------------------------------------------------------- inspection

def _00070_mov_report(path):
    with open(path, "rb") as fh:
        data = fh.read()
    lines = []
    top = _00043_read_boxes(data, 0, len(data))
    moov = _00044_find(data, top, "moov")
    if moov is None:
        return ["  no moov box"]
    children = _00043_read_boxes(data, moov[2], moov[3])
    mvhd = _00044_find(data, children, "mvhd")
    version = data[mvhd[2]]
    ts_off = mvhd[2] + (20 if version == 1 else 12)
    movie_ts = struct.unpack(">I", data[ts_off:ts_off + 4])[0]
    for child in children:
        if child[0] == "meta":
            lines += ["  movie metadata:"] + _00071_meta_items(data, child)
    for child in children:
        if child[0] != "trak":
            continue
        tid = _00054_tkhd_track_id(data, child)
        handler = _00055_handler(data, child)
        tboxes = _00043_read_boxes(data, child[2], child[3])
        mdia = _00044_find(data, tboxes, "mdia")
        mboxes = _00043_read_boxes(data, mdia[2], mdia[3])
        mdhd = _00044_find(data, mboxes, "mdhd")
        off = mdhd[2] + (20 if data[mdhd[2]] == 1 else 12)
        media_ts = struct.unpack(">I", data[off:off + 4])[0]
        node = _00044_find(data, mboxes, "minf")
        stbl = _00044_find(data, _00043_read_boxes(data, node[2], node[3]), "stbl")
        sboxes = _00043_read_boxes(data, stbl[2], stbl[3])
        stsd = _00044_find(data, sboxes, "stsd")
        entry = data[stsd[2] + 12:stsd[2] + 16].decode("latin-1")
        stsz = _00044_find(data, sboxes, "stsz")
        size, count = struct.unpack(">II", data[stsz[2] + 4:stsz[2] + 12])
        refs = ""
        tref = _00044_find(data, tboxes, "tref")
        if tref:
            for r in _00043_read_boxes(data, tref[2], tref[3]):
                refs += " %s->%s" % (r[0], struct.unpack(">I", data[r[2]:r[2] + 4])[0])
        start = ""
        edts = _00044_find(data, tboxes, "edts")
        if edts:
            elst = _00044_find(data, _00043_read_boxes(data, edts[2], edts[3]), "elst")
            n = struct.unpack(">I", data[elst[2] + 4:elst[2] + 8])[0]
            empty = 0
            for i in range(n):
                d, t = struct.unpack(">Ii", data[elst[2] + 8 + i * 12:elst[2] + 16 + i * 12])
                if t == -1:
                    empty += d
            if empty:
                start = " starts at %.4f s" % (empty / movie_ts)
        lines.append("  track %d: %s/%s, %d samples (size %s), timescale %d%s%s" % (
            tid, handler, entry, count, size if size else "varies", media_ts, refs, start))
        if entry == "mebx":
            keys = data[stsd[2] + 8:stsd[3]]
            for key in (_KEY_INFO, _KEY_STILL_TIME, _KEY_STILL_TRANSFORM):
                if key.encode() in keys:
                    lines.append("      key " + key)
    return lines


def _00071_meta_items(data, meta):
    inner = _00043_read_boxes(data, meta[2], meta[3])
    if inner and inner[0][0] not in ("hdlr", "keys", "ilst"):
        inner = _00043_read_boxes(data, meta[2] + 4, meta[3])
    keys_box = _00044_find(data, inner, "keys")
    ilst = _00044_find(data, inner, "ilst")
    if not keys_box or not ilst:
        return []
    names = []
    pos = keys_box[2] + 8
    for _ in range(struct.unpack(">I", data[keys_box[2] + 4:keys_box[2] + 8])[0]):
        size = struct.unpack(">I", data[pos:pos + 4])[0]
        names.append(data[pos + 8:pos + size].decode(errors="replace"))
        pos += size
    out = []
    for item in _00043_read_boxes(data, ilst[2], ilst[3]):
        index = struct.unpack(">I", item[0].encode("latin-1"))[0]
        for sub in _00043_read_boxes(data, item[2], item[3]):
            if sub[0] == "data":
                value = data[sub[2] + 8:sub[3]].decode(errors="replace")
                name = names[index - 1] if 0 < index <= len(names) else str(index)
                out.append("      %s = %s" % (name, value))
    return out


def _00072_jpeg_content_id(path):
    with open(path, "rb") as fh:
        jpg = fh.read()
    pos = 2
    while pos + 4 <= len(jpg) and jpg[pos] == 0xFF:
        marker = jpg[pos + 1]
        seg_len = struct.unpack(">H", jpg[pos + 2:pos + 4])[0]
        seg = jpg[pos + 4:pos + 2 + seg_len]
        if marker == 0xE1 and seg.startswith(b"Exif\x00\x00"):
            return _00073_tiff_content_id(seg[6:])
        if marker == 0xDA:
            break
        pos += 2 + seg_len
    return None


def _00073_tiff_content_id(tiff):
    end = ">" if tiff[:2] == b"MM" else "<"

    def ifd(offset):
        count = struct.unpack(end + "H", tiff[offset:offset + 2])[0]
        for i in range(count):
            e = offset + 2 + i * 12
            yield struct.unpack(end + "HHII", tiff[e:e + 12])

    exif_ptr = next((v for t, _, _, v in ifd(struct.unpack(end + "I", tiff[4:8])[0]) if t == 0x8769), None)
    if exif_ptr is None:
        return None
    for tag, _, count, value in ifd(exif_ptr):
        if tag == 0x927C:
            maker = tiff[value:value + count]
            if not maker.startswith(b"Apple iOS"):
                return None
            n = struct.unpack(">H", maker[14:16])[0]
            for i in range(n):
                t, typ, c, v = struct.unpack(">HHII", maker[16 + i * 12:28 + i * 12])
                if t == 0x11:
                    return maker[v:v + c].rstrip(b"\x00").decode()
    return None


def _00074_inspect(paths):
    for path in paths:
        print(path)
        low = path.lower()
        if low.endswith((".mov", ".mp4")):
            for line in _00070_mov_report(path):
                print(line)
        elif low.endswith((".jpg", ".jpeg")):
            print("  Apple ContentIdentifier =", _00072_jpeg_content_id(path))
        else:
            print("  (only .mov and .jpg are inspected)")


# ---------------------------------------------------------------- main flow

def _00079_strip_command(args):
    _00004_check_tools()
    for src in args.strip:
        root, ext = os.path.splitext(src)
        dst = _00005_strip_video(src, root + ".clean" + ext, video_only=False)
        left = _00006_list_metadata(dst)
        print("wrote", dst)
        print("  remaining tags:", ", ".join("%s=%s" % kv for kv in left.items()) or "none")


def _00080_make(args):
    _00004_check_tools()
    with tempfile.TemporaryDirectory() as clean_dir:
        before = _00006_list_metadata(args.video)
        args.video = _00005_strip_video(args.video, os.path.join(clean_dir, "source.mkv"), video_only=True)
        print("stripped source metadata (%d tags removed)" % max(0, len(before) - len(_00006_list_metadata(args.video))))
        _00081_make_from_clean(args)


def _00081_make_from_clean(args):
    source = _00010_probe(args.video)
    fill = None
    if args.fill:
        w, h = args.fill.lower().split("x")
        fill = (int(w), int(h))
    plan = _00020_plan(source, _00002_parse_time(args.start), args.length,
                       None if args.key is None else _00002_parse_time(args.key), args.fps, fill, args.speed)
    plan["audio"] = args.silent_audio
    if plan["hdr"]:
        filters = _00001_run(["ffmpeg", "-hide_banner", "-filters"]).decode()
        if " zscale " not in filters:
            raise _Fail("HDR input needs an ffmpeg with zscale (libzimg) for tone mapping")
        print("note: HDR input, tone-mapping to SDR (the wallpaper movie must be 8-bit)")

    name = args.name or "IMG_%04d" % (uuid.uuid4().int % 10000)
    os.makedirs(args.out, exist_ok=True)
    mov_path = os.path.join(args.out, name + ".MOV")
    photo_path = os.path.join(args.out, name + (".HEIC" if args.heic else ".JPG"))
    content_id = str(uuid.uuid4()).upper()

    with tempfile.TemporaryDirectory() as tmp:
        raw_still = os.path.join(tmp, "still.png" if args.heic else "still.jpg")
        print("encoding %.2f s from %.2f s, %dx%d @ %d fps, key photo at %.3f s ..." % (
            plan["length"], plan["start"], plan["video_size"][0], plan["video_size"][1],
            plan["fps"], plan["key_frame"] / plan["fps"]))
        _00030_encode_movie(args.video, plan, mov_path)
        frames = _00057_add_live_metadata(mov_path, content_id, plan)
        if frames <= plan["key_frame"]:
            raise _Fail("the movie has %d frames, fewer than the key photo needs" % frames)
        _00031_extract_still(args.video, plan, raw_still)
        if args.heic:
            _00063_write_heic(raw_still, photo_path, content_id, plan["still_size"])
        else:
            _00062_write_jpeg(raw_still, photo_path, content_id, plan["still_size"])

    _00001_run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", mov_path, "-map", "0:v", "-f", "null", "-"])
    print("content id:", content_id)
    print("wrote", photo_path)
    print("wrote", mov_path)
    if args.zip:
        zip_path = os.path.join(args.out, name + ".zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED) as zf:
            zf.write(photo_path, os.path.basename(photo_path))
            zf.write(mov_path, os.path.basename(mov_path))
        print("wrote", zip_path)


def _00090_main(argv=None):
    parser = argparse.ArgumentParser(
        description="Make an iPhone Live Photo (Lock Screen wallpaper ready) from a video.")
    parser.add_argument("video", nargs="?", help="input video (any format ffmpeg reads)")
    parser.add_argument("-s", "--start", default="0", help="start time: seconds, MM:SS or HH:MM:SS.ms (default 0)")
    parser.add_argument("-l", "--length", type=float, default=3.0, help="clip length in seconds, max 3 (default 3)")
    parser.add_argument("-k", "--key", default=None, help="key photo time inside the clip (default: middle, min 0.5 s)")
    parser.add_argument("--fps", type=int, default=30, help="frame rate, must divide 600 (default 30)")
    parser.add_argument("--fill", default=None, help="crop-to-fill size, e.g. 1080x1920 (default: keep shape, long side <= 1920)")
    parser.add_argument("-o", "--out", default=".", help="output folder (default: current)")
    parser.add_argument("-n", "--name", default=None, help="base file name (default IMG_####)")
    parser.add_argument("--heic", action="store_true", help="write the photo as HEIC (needs pillow-heif)")
    parser.add_argument("--speed", type=float, default=1.0, help="play the clip faster, e.g. 2 fits 6 s of video into 3 s")
    parser.add_argument("--silent-audio", action="store_true", help="add a silent AAC audio track like the camera's")
    parser.add_argument("--zip", action="store_true", help="also pack both files into NAME.zip")
    parser.add_argument("--inspect", nargs="+", metavar="FILE", help="print Live Photo metadata of .mov/.jpg files")
    parser.add_argument("--strip", nargs="+", metavar="FILE",
                        help="only strip metadata: write FILE.clean.EXT (stream copy, no re-encode)")
    args = parser.parse_args(argv)
    try:
        if args.strip:
            _00079_strip_command(args)
        elif args.inspect:
            _00074_inspect(args.inspect)
        elif args.video:
            _00080_make(args)
        else:
            parser.print_help()
            return 2
    except _Fail as err:
        print("error:", err, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_00090_main())
