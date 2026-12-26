"""Video negotiation. Keep legacy viewers on H.264 and require a working encoder."""
from fractions import Fraction


def choices(start, caps):
    preferred = start.get("codec", "auto")
    return [c for c in ("av1", "hevc") if c in caps and preferred in ("auto", c)] + ["h264"]


def wire_codec(name):
    return next((c for c in ("av1", "hevc") if name.startswith(c)), "h264")


def backend_name(name):
    return {"nvenc": "NVENC", "qsv": "Intel QSV", "amf": "AMD AMF"}.get(
        name.split("_")[-1], "x264 (процессор)")


def choose_encoder(codecs):
    # Runs inside the encoder process. An installed FFmpeg codec alone proves nothing about the GPU.
    import av
    for codec in codecs:
        for hw in ("nvenc", "qsv", "amf"):
            name = codec + "_" + hw
            try:
                ctx = av.CodecContext.create(name, "w")
                ctx.width, ctx.height = 640, 480
                ctx.time_base, ctx.pix_fmt = Fraction(1, 30), "nv12"
                ctx.open()
                return name
            except Exception:
                continue
    return "libx264"


def open_decoder(codec, hardware=True):
    import av
    from av.codec.context import Flags
    if hardware:
        try:
            from av.codec.hwaccel import HWAccel
            ctx = av.CodecContext.create(codec, "r", hwaccel=HWAccel("d3d11va", allow_software_fallback=False))
            ctx.flags |= Flags.low_delay
            ctx.open()
            return ctx, True
        except Exception:
            pass
    ctx = av.CodecContext.create("libdav1d" if codec == "av1" else codec, "r")
    ctx.flags |= Flags.low_delay
    ctx.thread_count = 2
    ctx.open()
    return ctx, False
