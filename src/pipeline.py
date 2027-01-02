"""
pipeline.py — encoder choice and the decode chain, independent of the source.
The chain is argv lists, one per stage, run by procchain.ProcessChain without
a shell:

    <source video command>              # Annex B H.264 + MVC (see sources.py)
      | edge264mvc_test - -O              # MVC -> Y4M SBS 3840x1080
      | ffmpeg -i - <source audio> ...  # encode + audio -> output
"""
import glob
import logging
import subprocess
import threading
from dataclasses import dataclass

from osplatform import APPLE_SILICON, MACOS, WINDOWS
from sources import Source

log = logging.getLogger("bd3d_fs")

# Video encoders, best first. Bitrate is constant (CBR) because the virtual
# file maps bytes to seconds linearly. VAAPI only encodes frames already in
# a hardware surface, hence its device (baked in here: no --vaapi-device
# option, see pick_encoder()) and FILTER_SUFFIX below. "{b}" / "{half}" /
# "{device}" are placeholder tokens, replaced element-wise by encoder_args().
ENCODERS = {
    "nvenc": ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "cbr", "-b:v", "{b}",
              "-maxrate", "{b}", "-bufsize", "{half}", "-forced-idr", "1"],
    "vaapi": ["-vaapi_device", "{device}", "-c:v", "h264_vaapi", "-rc_mode", "CBR",
              "-b:v", "{b}", "-maxrate", "{b}", "-bufsize", "{half}"],
    "x264": ["-c:v", "libx264", "-preset", "veryfast", "-b:v", "{b}", "-maxrate", "{b}",
             "-bufsize", "{half}", "-x264-params", "nal-hrd=cbr"],
    # macOS, only when forced (#99): the target and its ceiling, plus
    # -constant_bit_rate 1 where VideoToolbox has it (encoder_args)
    "videotoolbox": ["-c:v", "h264_videotoolbox", "-b:v", "{b}", "-maxrate", "{b}",
                     "-bufsize", "{half}"],
}

# a per-encoder filter chain appended to the video output of every graph that
# feeds the encoder (decode_command's branches, VirtualFile.filler_command):
# h264_vaapi only takes frames already uploaded to the GPU
FILTER_SUFFIX = {"nvenc": "", "vaapi": "format=nv12,hwupload", "x264": "", "videotoolbox": ""}


@dataclass(frozen=True)
class Quality:
    name: str         # "normal" / "light" / "heavy"
    video: int        # video bit/s
    muxrate: int      # bit/s of the whole TS: video + audio + muxer headroom

    @property
    def bytes_per_sec(self) -> int:
        return self.muxrate // 8


# The byte <-> time mapping needs one constant bitrate per file, so a file cannot
# adapt to the network like a streaming service: a "light" version is offered
# next to the normal one instead, for rooms with weak Wi-Fi.
QUALITIES = {
    ("3d", "normal"): Quality("normal", 20_000_000, 24_000_000),   # 3840x1080 SBS
    ("3d", "heavy"): Quality("heavy", 37_000_000, 44_000_000),
    ("3d", "light"): Quality("light", 8_000_000, 10_000_000),
    ("2d", "normal"): Quality("normal", 12_000_000, 15_000_000),   # 1920x1080
    ("2d", "heavy"): Quality("heavy", 27_000_000, 32_000_000),
    ("2d", "light"): Quality("light", 5_000_000, 6_500_000),
    ("dvd", "normal"): Quality("normal", 4_000_000, 5_000_000),    # 1024x576 / 854x480
    ("dvd", "light"): Quality("light", 1_800_000, 2_400_000),
}


def quality_for(source: Source, level: str) -> Quality:
    return QUALITIES[(source.quality_key, level)]


def encoder_codec(encoder: str) -> str:
    """The video codec ffmpeg is asked for: h264_nvenc, h264_vaapi, libx264."""
    args = ENCODERS[encoder]
    return args[args.index("-c:v") + 1]


def encoder_args(encoder: str, video_bitrate: int, vaapi_device: str = "") -> list[str]:
    kbit = video_bitrate // 1000
    sub = {"{b}": f"{kbit}k", "{half}": f"{kbit // 2}k", "{device}": vaapi_device}
    args = [sub.get(tok, tok) for tok in ENCODERS[encoder]]
    if encoder == "videotoolbox" and APPLE_SILICON:
        args += ["-constant_bit_rate", "1"]    # Apple Silicon only (#99)
    return args


def filter_suffix(encoder: str) -> str:
    return FILTER_SUFFIX[encoder]


def with_filter_suffix(graph: str, suffix: str) -> str:
    """`graph`, a filter_complex chain ending in the label '[v]', with `suffix`
    (filter_suffix(), e.g. VAAPI's format=nv12,hwupload) chained onto its video
    output just before that label. `graph` unchanged when `suffix` is empty."""
    return f"{graph[:-len('[v]')]},{suffix}[v]" if suffix else graph


# bitrate of the probe: any CBR value the real pipeline could use will do
_PROBE_BITRATE = 8_000_000


def _test_encode(encoder: str, *, vaapi_device: str = "") -> bool:
    """A real 1-frame encode with the encoder's real arguments (CBR included):
    the only reliable way to tell an encoder ffmpeg knows the name of from one
    that actually works here (the right GPU, the right driver, the rate control
    the pipeline needs) — never a silent fallback for a choice (forced or
    automatic) that looks right on paper but fails the moment it decodes
    something."""
    suffix = FILTER_SUFFIX[encoder]
    vf = ["-vf", suffix] if suffix else []
    test = subprocess.run(
        ["ffmpeg", "-v", "quiet", "-f", "lavfi", "-i", "color=s=256x256", *vf,
         "-frames:v", "1", *encoder_args(encoder, _PROBE_BITRATE, vaapi_device),
         "-f", "null", "-"],
        check=False,
    )
    return test.returncode == 0


def _vaapi_device_that_works() -> str | None:
    """The first /dev/dri/renderD* that actually encodes h264_vaapi: on a
    machine with both an Intel and an NVIDIA GPU, the NVIDIA render node
    exists but its VA driver does not encode (seen on the test PC, SPN#156)."""
    for device in sorted(glob.glob("/dev/dri/renderD*")):
        if _test_encode("vaapi", vaapi_device=device):
            return device
    return None


def auto_encoders() -> list[str]:
    """The encoders --encoder auto tries, in order, on this platform; the last
    one, x264, is not tested (nothing is left to fall back to). macOS gets x264
    only: h264_videotoolbox was never run on a real Mac, and one that went over
    muxrate would break the byte <-> time mapping of the files (seeking), so it
    is used only when asked for (--encoder videotoolbox) until #308."""
    if MACOS:
        return ["x264"]
    return ["nvenc", "vaapi", "x264"]


def encoder_choices() -> tuple[str, ...]:
    """The --encoder values this system can have — what the tray's window offers
    (#284): pick_encoder stops at start on the others. videotoolbox only on
    macOS; no VAAPI off Linux (Windows has no VA stack); no NVENC on macOS."""
    if MACOS:
        return ("auto", "x264", "videotoolbox")
    return ("auto", "nvenc", "x264") if WINDOWS else ("auto", "nvenc", "vaapi", "x264")


def pick_encoder(requested: str = "auto") -> tuple[str, str]:
    """(encoder, vaapi_device): vaapi_device is "" unless encoder == "vaapi".

    'auto' tries auto_encoders() in order, each GPU with a real test encode
    (VAAPI scanning /dev/dri/renderD*), falling back to x264 (CPU, untested:
    nothing is left to fall back to). A forced encoder (anything but "auto")
    whose test encode fails stops the program instead of silently falling back."""
    if requested not in ("auto", *ENCODERS):
        raise ValueError(f"unknown encoder {requested!r}")
    if requested == "videotoolbox":
        if not MACOS:
            raise SystemExit("--encoder videotoolbox: only on macOS")
        if not _test_encode("videotoolbox"):
            raise SystemExit("--encoder videotoolbox: the test encode failed, no usable "
                             "VideoToolbox H.264 encoder here")
        log.warning("--encoder videotoolbox: h264_videotoolbox was never run on a real Mac "
                    "(#308); if seeking lands at the wrong time, use the default x264")
        return "videotoolbox", ""
    order = auto_encoders() if requested == "auto" else [requested]
    for encoder in order:
        if encoder == "x264":
            if requested == "x264" and not _test_encode("x264"):
                raise SystemExit("--encoder x264: the test encode failed")
            return "x264", ""
        if encoder == "vaapi":
            device = _vaapi_device_that_works()
            if device is not None:
                return "vaapi", device
        elif _test_encode(encoder):
            return encoder, ""
    if requested == "nvenc":
        raise SystemExit("--encoder nvenc: the test encode failed, no usable NVENC GPU here")
    raise SystemExit("--encoder vaapi: the test encode failed on every /dev/dri/renderD* device")


# ffmpeg's words when it cannot open an encoder (fftools/ffmpeg_enc.c; 4.x ended
# them with "for output stream #0:0 -- ..."), which encoder_could_not_open() looks for
_ENCODER_NOT_OPENED = "Error while opening encoder"


def encoder_could_not_open(lines: list[str]) -> bool:
    """Whether ffmpeg said, in these lines of a pipeline log, that it could not
    open the encoder (#273). Only that is a reason to leave the GPU chosen at
    start: an ffmpeg that wrote nothing and exited with an error for another
    reason (an input that gave it nothing: "Could not open encoder before EOF")
    would only fail the same way again with x264."""
    return any(_ENCODER_NOT_OPENED in line for line in lines)


class _RunEncoder:
    """The encoder the pipelines of this run are built with: the one pick_encoder()
    chose at start, or x264 once a pipeline's encoder could not open (#273).

    The startup test encode is a tiny one, 256x256: it fits in the video memory
    another program left free where the real 1080p encode does not (seen with a
    local LLM holding 5.5 GB: every pipeline failed with
    "h264_nvenc ... CUDA_ERROR_OUT_OF_MEMORY"). Retrying the GPU at every seek
    would pay that failure every time, so the first pipeline to fall back
    switches the whole run: no per-seek retry, ever."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._fallback: str | None = None

    def now(self, chosen: str) -> str:
        return self._fallback or chosen

    def fall_back_to_x264(self) -> bool:
        """x264 from now on, whatever was chosen. True when this call is the one
        that switched the run; False when another pipeline had already."""
        with self._lock:
            if self._fallback is not None:
                return False
            self._fallback = "x264"
            return True


RUN = _RunEncoder()


def encoder_in_use(chosen: str) -> str:
    """The encoder to build a pipeline with now: `chosen`, or x264 once a pipeline
    of this run fell back to it (RUN)."""
    return RUN.now(chosen)


def fall_back_to_x264() -> bool:
    return RUN.fall_back_to_x264()


def decode_command(source: Source, start: float, output_args: list[str],
                   filter_suffix: str = "") -> list[list[str]]:
    """The decode chain from keyframe `start`, one argv per stage (see the
    module docstring); run with procchain.ProcessChain, stage 0 first.

    output_args: codecs and output of the last ffmpeg. filter_suffix: the
    chosen encoder's (see pipeline.filter_suffix()), chained onto the video
    output of whichever branch below feeds the encoder."""
    if source.two_d:
        # 2D Blu-ray / DVD: one stream with video, audio and maybe a subtitle
        # track, ffmpeg decodes it all; the subtitle is drawn onto the picture
        pre, post = source.pre_filter or "null", source.post_filter or "null"
        if source.sub is not None:
            graph = (f"[{source.video_map}]{pre}[pre];"
                     f"[pre][{source.sub_ref(0)}]overlay=eof_action=pass[ov];[ov]{post}[v]")
            sub_args = source.sub_decoder_args()
        else:
            graph, sub_args = f"[{source.video_map}]{pre},{post}[v]", []
        graph = with_filter_suffix(graph, filter_suffix)
        return [
            source.video_command(start),
            ["ffmpeg", "-nostdin", "-v", "warning", *sub_args, "-f", source.input_format,
             *source.probe_args, "-i", "-",
             "-filter_complex", graph, "-map", "[v]", *source.audio_map(0), *output_args],
        ]
    # 3D: the subtitle comes with the audio (input #1) and is drawn on both halves,
    # each copy moved inward so that it floats slightly in front of the screen
    if source.sub is not None:
        d, half = source.sub_depth, int(source.frame_size.split("x")[0]) // 2
        graph = (f"[{source.sub_ref(1)}]split[sa][sb];"
                 f"[0:v][sa]overlay=x={d}:y=0:eof_action=pass[l];"
                 f"[l][sb]overlay=x={half - d}:y=0:eof_action=pass[v]")
        graph = with_filter_suffix(graph, filter_suffix)
        video, sub_args = ["-filter_complex", graph, "-map", "[v]"], source.sub_decoder_args()
    elif filter_suffix:
        graph = f"[0:v]{filter_suffix}[v]"
        video, sub_args = ["-filter_complex", graph, "-map", "[v]"], []
    else:
        video, sub_args = ["-map", "0:v"], []
    return [
        source.video_command(start),
        ["edge264mvc_test", "-", "-O"],
        ["ffmpeg", "-nostdin", "-v", "warning", "-i", "-", *sub_args, *source.audio_input(start),
         *video, *source.audio_map(), *output_args],
    ]
