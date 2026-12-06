"""Join verified takes from one purchase, preserve original browser response times and write chapter markers."""

import os
import json
import subprocess
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

WORK = Path(os.getenv("JOURNEY_WORK", ".local/journey")).resolve()
OUT = Path("output/数码店买家全流程").resolve()
PARTS = WORK / "parts-realtime"
GROUPS = [
    (
        "售前咨询 · 从柜台距离到优惠方案",
        [
            ("consult", "用途、端口与供电"),
            ("compare", "估算距离、查库存与同档比价、比较两套实付"),
        ],
    ),
    (
        "订单查询 · 定位超时路段与复查签收",
        [
            ("track", "次日履约快照：深圳到站后，下一段扫描超过约定时限"),
            ("arrive", "分清本站停留与区间耗时，复核最终签收"),
            ("station","签收后逐站复核：离站扫描、本站停留与站内目标"),
        ],
    ),
    (
        "售后退款 · 回看购前原话，核验按件退款",
        [
            ("return", "核对购前选择、七日窗口、商品完好与部分退款"),
            ("receipt", "买家登记寄回，核对原渠道到账"),
        ],
    ),
    (
        "投诉处理 · 买家取证后再交接",
        [("dispute", "同单另一件到货有损，上传示例照片并交争议专席"), ("followup","买家查看专席公开答复和原工单进度")],
    ),
]


def run(*args, cwd=None):
    return subprocess.check_output([str(a) for a in args], encoding="utf8", cwd=cwd)


def probe(f):
    return json.loads(
        run(
            "ffprobe",
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-show_chapters",
            "-of",
            "json",
            f,
        )
    )


CLOCK_STYLE = """[Script Info]
ScriptType: v4.00+
PlayResX: 1600
PlayResY: 900
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Clock,Microsoft YaHei,22,&H00FFFFFF,&H00FFFFFF,&H181B352D,&H181B352D,0,0,0,0,100,100,0,0,3,3,0,9,12,14,66,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def ass_time(seconds):
    ticks = round(seconds * 100)
    return f"{ticks//360000}:{ticks//6000%60:02d}:{ticks//100%60:02d}.{ticks%100:02d}"


def encode(scene, title, cid):
    candidates = sorted(WORK.glob(scene + "-*/take.json"), reverse=True)
    for src in candidates:
        t = json.loads(src.read_text("utf8"))
        if t["ok"] and t["cid"] == cid:
            break
    else:
        raise ValueError("缺少本单片段 " + scene)
    raw = next(src.parent.glob("*.webm"))
    end = min(float(probe(raw)["format"]["duration"]) - 0.04, t["times"]["end"])
    start = t["times"]["start"]
    # Take timestamps come from the browser recorder's monotonic clock. Preserve every
    # frame between the two scene marks, including all model and tool waits.
    first, last = round(start * 25), round(end * 25)
    windows = []
    questions = [f for f in t["facts"] if f.get("request") and f.get("input")]
    assert len(questions) == len(t["waits"])
    cues = []
    for (a, b), question in zip(t["waits"], questions):
        assert start <= a < b <= end
        windows.append(dict(input=question["input"], request=question["request"],
                            start=round(a - first / 25, 3), end=round(b - first / 25, 3)))
        # This is an editorial clock, measured after the send-button click handler.
        at = a
        while at < b:
            until = min(at + 1, b)
            cues.append(f"Dialogue: 0,{ass_time(at-first/25)},{ass_time(until-first/25)},Clock,,0,0,0,,"
                        f"等待客服回复  ·  {round(at-a)} 秒")
            at = until
    filters = f"fps=25,trim=start_frame={first}:end_frame={last},setpts=PTS-STARTPTS"
    if cues:
        captions = scene + "-wait.ass"
        (PARTS / captions).write_text(CLOCK_STYLE + "\n".join(cues) + "\n", "utf8")
        filters += f",ass={captions}"
    dest = PARTS / (scene + ".mp4")
    if not dest.exists() or dest.stat().st_mtime < max(src.stat().st_mtime, Path(__file__).stat().st_mtime):
        run(
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            raw,
            "-an",
            "-vf",
            filters,
            "-c:v",
            "libx264",
            "-crf",
            "17",
            "-preset",
            "medium",
            "-pix_fmt",
            "yuv420p",
            "-r",
            "25",
            "-video_track_timescale",
            "25000",
            dest, cwd=PARTS,
        )
    frames = int(probe(dest)["streams"][0]["nb_frames"])
    assert frames == last - first, (scene, frames, last - first)
    return dict(
        wait_windows=windows,
        source_frames=[first, last],
        scene=scene,
        title=title,
        frames=frames,
        facts=t["facts"],
    )


def subtime(t):
    ms = round(t * 1000)
    return (
        f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"
    )


def assemble():
    st = json.loads((WORK / "transaction.json").read_text("utf8"))
    PARTS.mkdir(exist_ok=True)
    OUT.mkdir(exist_ok=True)
    with ThreadPoolExecutor(2) as pool:
        jobs = [
            pool.submit(encode, k, v, st["cid"])
            for _, scenes in GROUPS
            for k, v in scenes
        ]
        rows = [j.result() for j in jobs]
    pos = 0
    for r in rows:
        r["start"] = pos / 25
        pos += r["frames"]
        r["end"] = pos / 25
    by = {r["scene"]: r for r in rows}
    paid = by["compare"]["facts"][-1]["quote"]
    refund = by["receipt"]["facts"][-1]["refund"]
    ticket = by["dispute"]["facts"][-1]["ticket"]
    assert (
        paid["paid"] == 27800
        and refund["amount"] == 20669
        and refund["funds"] == "completed"
    )
    assert ticket["ref"] == st["ticket"] and refund["id"] == st["op"]
    assert by["followup"]["facts"][-1]["ref"] == st["ticket"]
    station = by["station"]["facts"][-1]["route"][0]
    assert station["parcel"] == st["package"]
    assert station["legs"][1]["dwell_state"] == "站内超时"
    assert all(
        by[s]["facts"][-1]["route"][0]["parcel"] == st["package"]
        for s in ("track", "arrive")
    )
    meta = [";FFMETADATA1", "title=数码店 · 从双屏选购到按件退货"]
    chapters = []
    for title, scenes in GROUPS:
        a = by[scenes[0][0]]["start"]
        b = by[scenes[-1][0]]["end"]
        chapters.append(dict(title=title, start=a, end=b))
        meta += [
            "[CHAPTER]",
            "TIMEBASE=1/1000",
            f"START={round(a * 1000)}",
            f"END={round(b * 1000)}",
            "title=" + title,
        ]
    (PARTS / "chapters.txt").write_text("\n".join(meta) + "\n", "utf8")
    (PARTS / "concat.txt").write_text(
        "".join("file '" + r["scene"] + ".mp4'\n" for r in rows), "utf8"
    )
    (PARTS / "captions.srt").write_text(
        "\n\n".join(
            f"{i}\n{subtime(r['start'] + 0.1)} --> {subtime(r['start'] + 5)}\n{r['title']}"
            for i, r in enumerate(rows, 1)
        )
        + "\n",
        "utf8",
    )
    dst = OUT / "数码店_从双屏选购到按件退货.mp4"
    run(
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        PARTS / "concat.txt",
        "-f",
        "ffmetadata",
        "-i",
        PARTS / "chapters.txt",
        "-i",
        PARTS / "captions.srt",
        "-map",
        "0:v",
        "-map",
        "2:s",
        "-map_metadata",
        "1",
        "-map_chapters",
        "1",
        "-c:v",
        "copy",
        "-c:s",
        "mov_text",
        "-metadata:s:s:0",
        "language=zho",
        "-disposition:s:0",
        "default",
        "-movflags",
        "+faststart",
        dst,
    )
    info = probe(dst)
    assert len(info["chapters"]) == 4 and int(info["streams"][0]["nb_frames"]) == pos
    run(
        "ffmpeg",
        "-v",
        "error",
        "-xerror",
        "-i",
        dst,
        "-map",
        "0:v",
        "-f",
        "null",
        "NUL",
    )
    (OUT / "本次业务回执.json").write_text(
        json.dumps(
            dict(transaction=st, chapters=chapters, duration=pos / 25, scenes=rows),
            ensure_ascii=False,
            indent=2,
        ),
        "utf8",
    )
    print(pos / 25, chapters)


if __name__ == "__main__":
    assemble()
