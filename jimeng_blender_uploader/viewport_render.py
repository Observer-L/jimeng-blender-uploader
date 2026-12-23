"""Viewport preview movie generation for Blender."""

from __future__ import annotations

import array
import datetime
import os
import shutil
import struct
import sys
import wave
from contextlib import contextmanager

import bpy

from . import dcc_config, settings, upload_bridge


class ViewportRenderError(RuntimeError):
    pass


FALLBACK_ORIGINAL_WIDTH = 1280.0
FALLBACK_ORIGINAL_HEIGHT = 720.0
DEFAULT_MATERIAL_BASE_COLOR = (0.8, 0.8, 0.8, 1.0)
DEFAULT_MATERIAL_ROUGHNESS = 0.5
DEFAULT_MATERIAL_METALLIC = 0.0
TEXTURE_NODE_TYPES = {
    "TEX_BRICK",
    "TEX_CHECKER",
    "TEX_ENVIRONMENT",
    "TEX_GRADIENT",
    "TEX_IMAGE",
    "TEX_MAGIC",
    "TEX_MUSGRAVE",
    "TEX_NOISE",
    "TEX_VORONOI",
    "TEX_WAVE",
}
DEFAULT_NODE_TYPES = {"OUTPUT_MATERIAL", "BSDF_PRINCIPLED"}


def _positive_float(value, fallback):
    try:
        parsed = float(value)
    except Exception:
        return fallback
    return parsed if parsed > 0 else fallback


def _even_dimension(value):
    try:
        parsed = int(float(value))
    except Exception:
        parsed = 2
    if parsed % 2:
        parsed -= 1
    return max(2, parsed)


def _close_float(left, right, tolerance=0.025):
    try:
        return abs(float(left) - float(right)) <= tolerance
    except Exception:
        return False


def _close_color(left, right, tolerance=0.025):
    try:
        left_values = tuple(float(value) for value in left)
        right_values = tuple(float(value) for value in right)
    except Exception:
        return False
    count = min(len(left_values), len(right_values))
    return all(
        _close_float(left_values[index], right_values[index], tolerance)
        for index in range(count)
    )


def _input_default(node, name, fallback=None):
    socket = getattr(node, "inputs", {}).get(name) if node else None
    if socket is None:
        return fallback
    return getattr(socket, "default_value", fallback)


def _first_node_by_type(node_tree, node_type):
    for node in getattr(node_tree, "nodes", ()) or ():
        if getattr(node, "type", None) == node_type:
            return node
    return None


def material_preview_reason(material):
    """Return a reason when a material should be preserved in preview exports."""
    if material is None:
        return ""

    node_tree = getattr(material, "node_tree", None)
    if node_tree:
        for node in node_tree.nodes:
            node_type = getattr(node, "type", "")
            if node_type == "TEX_IMAGE" and getattr(node, "image", None):
                return "image texture node"
            if node_type in TEXTURE_NODE_TYPES and node_type != "TEX_IMAGE":
                return "procedural texture node"

        for node in node_tree.nodes:
            if getattr(node, "type", "") not in DEFAULT_NODE_TYPES:
                return "custom shader node"

        principled = _first_node_by_type(node_tree, "BSDF_PRINCIPLED")
        if principled:
            base_color = _input_default(principled, "Base Color", DEFAULT_MATERIAL_BASE_COLOR)
            metallic = _input_default(principled, "Metallic", DEFAULT_MATERIAL_METALLIC)
            roughness = _input_default(principled, "Roughness", DEFAULT_MATERIAL_ROUGHNESS)
            alpha = _input_default(principled, "Alpha", 1.0)
            emission_strength = _input_default(principled, "Emission Strength", 0.0)

            if not _close_color(base_color, DEFAULT_MATERIAL_BASE_COLOR):
                return "non-default base color"
            if not _close_float(metallic, DEFAULT_MATERIAL_METALLIC):
                return "non-default metallic"
            if not _close_float(roughness, DEFAULT_MATERIAL_ROUGHNESS):
                return "non-default roughness"
            if not _close_float(alpha, 1.0):
                return "non-default alpha"
            if not _close_float(emission_strength, 0.0):
                return "emission"

    if not _close_color(getattr(material, "diffuse_color", DEFAULT_MATERIAL_BASE_COLOR), DEFAULT_MATERIAL_BASE_COLOR):
        return "non-default diffuse color"

    # An assigned material can differ through coat, IOR, normal, transmission,
    # or other inputs not covered above. Never replace it with a white material.
    return "assigned material"


def object_material_preview_reason(obj):
    if getattr(obj, "hide_render", False):
        return ""
    try:
        if hasattr(obj, "visible_get") and not obj.visible_get():
            return ""
    except Exception:
        pass
    for slot in getattr(obj, "material_slots", ()) or ():
        reason = material_preview_reason(getattr(slot, "material", None))
        if reason:
            return reason
    return ""


def scene_has_material_preview(scene):
    return any(object_material_preview_reason(obj) for obj in getattr(scene, "objects", ()) or ())


def preview_mode_for_scene(scene):
    return "material" if scene_has_material_preview(scene) else "solid"


def original_resolution(scene):
    render = scene.render
    percentage = _positive_float(getattr(render, "resolution_percentage", 100), 100.0) / 100.0
    width = _positive_float(getattr(render, "resolution_x", 0), 0.0) * percentage
    height = _positive_float(getattr(render, "resolution_y", 0), 0.0) * percentage
    if width <= 0 or height <= 0:
        return FALLBACK_ORIGINAL_WIDTH, FALLBACK_ORIGINAL_HEIGHT
    return width, height


def _resolution_key(scene):
    return dcc_config.normalize_resolution_key(
        getattr(scene, "jimeng_resolution", "") or dcc_config.DEFAULT_RESOLUTION_KEY
    )


def _target_short_edge(scene):
    spec = dcc_config.export_resolution_spec(_resolution_key(scene))
    if spec.get("origin"):
        return 0.0
    short_edge = _positive_float(spec.get("short_edge"), 0.0)
    if short_edge > 0:
        return short_edge
    spec = dcc_config.export_resolution_spec(
        getattr(scene, "jimeng_resolution", "") or dcc_config.DEFAULT_RESOLUTION_KEY
    )
    width = _positive_float(spec.get("width"), FALLBACK_ORIGINAL_WIDTH)
    height = _positive_float(spec.get("height"), FALLBACK_ORIGINAL_HEIGHT)
    return max(2.0, min(width, height))


def scale_factor_for_scene(scene):
    width, height = original_resolution(scene)
    if width <= 0 or height <= 0:
        return 1.0
    target_short_edge = _target_short_edge(scene)
    if target_short_edge <= 0:
        return 1.0
    return min(1.0, target_short_edge / min(width, height))


def export_resolution(scene):
    original_width, original_height = original_resolution(scene)
    if _resolution_key(scene) == "origin":
        return _even_dimension(original_width), _even_dimension(original_height)
    scale = scale_factor_for_scene(scene)
    return (
        _even_dimension(original_width * scale),
        _even_dimension(original_height * scale),
    )


def _resolution(scene, _config):
    return export_resolution(scene)


def _camera(scene):
    camera = getattr(scene, "jimeng_camera", None)
    if camera and camera.type == "CAMERA":
        return camera
    active = getattr(scene, "camera", None)
    if active and active.type == "CAMERA":
        scene.jimeng_camera = active
        return active
    raise ViewportRenderError("Choose a valid Blender camera before exporting to Dreamina.")


def _frame_range(scene):
    start = int(getattr(scene, "jimeng_frame_start", scene.frame_start))
    end = int(getattr(scene, "jimeng_frame_end", scene.frame_end))
    if start > end:
        raise ViewportRenderError("Frame Start must be less than or equal to Frame End.")
    return start, end


def _output_path(scene, camera, preview_mode):
    output_dir = bpy.path.abspath(scene.jimeng_output_dir or settings.default_output_dir())
    if not os.path.isdir(output_dir):
        os.makedirs(output_dir)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    name = camera.name.replace(os.sep, "_")
    prefix = "material_preview" if preview_mode == "material" else "white_model"
    return os.path.join(output_dir, "{0}_{1}_{2}.mp4".format(prefix, name, stamp))


def split_batch_output_dir(scene, camera, preview_mode=None):
    mode = preview_mode or preview_mode_for_scene(scene)
    output_dir = bpy.path.abspath(scene.jimeng_output_dir or settings.default_output_dir())
    if not os.path.isdir(output_dir):
        os.makedirs(output_dir)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    name = camera.name.replace(os.sep, "_")
    prefix = "material_preview" if mode == "material" else "white_model"
    batch_dir = os.path.join(output_dir, "{0}_{1}_{2}_parts".format(prefix, name, stamp))
    os.makedirs(batch_dir, exist_ok=True)
    return batch_dir


def split_segment_output_path(batch_dir, camera, preview_mode, index, start_frame, end_frame):
    os.makedirs(batch_dir, exist_ok=True)
    name = camera.name.replace(os.sep, "_")
    prefix = "material_preview" if preview_mode == "material" else "white_model"
    filename = "{0}_{1}_part{2:02d}_f{3:04d}-{4:04d}.mp4".format(
        prefix,
        name,
        int(index),
        int(start_frame),
        int(end_frame),
    )
    return os.path.join(batch_dir, filename)


def _frame_sequence_dir(output_path):
    root, _ext = os.path.splitext(output_path)
    frames_dir = root + "_frames"
    if os.path.isdir(frames_dir):
        shutil.rmtree(frames_dir)
    os.makedirs(frames_dir)
    return frames_dir


def _first_existing_frame(frames_dir):
    for name in sorted(os.listdir(frames_dir)):
        if name.lower().endswith(".png"):
            return os.path.join(frames_dir, name)
    return None


def _validate_rendered_frames(frames_dir, start_frame, end_frame=None):
    """Verify rendered PNG frames exist and cover the full consecutive range without step gaps."""
    png_names = {
        name for name in os.listdir(frames_dir) if name.lower().endswith(".png")
    }
    if not png_names:
        raise ViewportRenderError("Blender did not create any PNG frames: {0}".format(frames_dir))

    if end_frame is None:
        return len(png_names)

    start_i = int(start_frame)
    end_i = int(end_frame)
    expected_count = max(1, end_i - start_i + 1)
    missing = [
        frame
        for frame in range(start_i, end_i + 1)
        if "frame_{0:04d}.png".format(frame) not in png_names
    ]
    if missing:
        sample = ", ".join(str(frame) for frame in missing[:5])
        if len(missing) > 5:
            sample += ", ..."
        raise ViewportRenderError(
            "Incomplete PNG sequence in {0}: expected {1} consecutive frames ({2}..{3}), "
            "found {4} PNG(s); first missing: {5}".format(
                frames_dir, expected_count, start_i, end_i, len(png_names), sample
            )
        )
    return expected_count


def _mp4_video_frame_count(mp4_path):
    """Return encoded video sample count from MP4 stsz box, or None if unavailable."""
    try:
        with open(mp4_path, "rb") as stream:
            data = stream.read()
    except OSError:
        return None

    size_total = len(data)

    def _find_boxes(start, end):
        pos = start
        while pos + 8 <= end:
            box_size, box_type = struct.unpack(">I4s", data[pos : pos + 8])
            header_len = 8
            if box_size == 1:
                if pos + 16 > end:
                    break
                box_size = struct.unpack(">Q", data[pos + 8 : pos + 16])[0]
                header_len = 16
            elif box_size == 0:
                box_size = end - pos
            if box_size < header_len or pos + box_size > end:
                break
            yield box_type.decode("latin1"), pos + header_len, pos + box_size
            pos += box_size

    def _scan_trak(start, end):
        handler = None
        sample_count = None
        for btype, bstart, bend in _find_boxes(start, end):
            if btype == "mdia":
                for mtype, mstart, mend in _find_boxes(bstart, bend):
                    if mtype == "hdlr" and mstart + 12 <= mend:
                        handler = data[mstart + 8 : mstart + 12].decode("latin1")
                    elif mtype == "minf":
                        for stype, sstart, send in _find_boxes(mstart, mend):
                            if stype == "stbl":
                                for xtype, xstart, xend in _find_boxes(sstart, send):
                                    if xtype == "stsz" and xstart + 12 <= xend:
                                        sample_count = struct.unpack(">I", data[xstart + 8 : xstart + 12])[0]
        if handler == "vide":
            return sample_count
        return None

    for btype, bstart, bend in _find_boxes(0, size_total):
        if btype == "moov":
            for ttype, tstart, tend in _find_boxes(bstart, bend):
                if ttype == "trak":
                    cnt = _scan_trak(tstart, tend)
                    if cnt is not None:
                        return cnt
    return None


def _vse_strips(scene):
    se = getattr(scene, "sequence_editor", None)
    if se is None:
        return ()
    if hasattr(se, "strips"):
        return se.strips
    return getattr(se, "sequences", ())


def _use_audio_enabled_value():
    """Return the Scene.use_audio value that enables VSE audio output in this Blender version.

    Blender 4.x uses use_audio as Mute Audio (False = audible), whereas
    Blender 5.0+ inverted it to Play Audio (True = audible).
    """
    return tuple(getattr(bpy.app, "version", (4, 0, 0))) >= (5, 0, 0)


def _strip_channel_muted(scene, strip):
    se = getattr(scene, "sequence_editor", None)
    channels = getattr(se, "channels", None) if se is not None else None
    ch_idx = getattr(strip, "channel", None)
    if channels is None or ch_idx is None:
        return False
    try:
        ch = channels[ch_idx]
        return bool(getattr(ch, "mute", False))
    except Exception:
        return False


def _strip_bounds(strip):
    st_start = float(getattr(strip, "frame_final_start", getattr(strip, "frame_start", 0.0)))
    if hasattr(strip, "frame_final_end"):
        st_end = float(strip.frame_final_end)
    else:
        st_end = st_start + float(getattr(strip, "frame_final_duration", 0.0))
    return st_start, st_end


def _audible_vse_sound_strips(scene, frame_start=None, frame_end=None):
    """Return unmuted, non-zero-volume VSE SOUND strips, optionally overlapping [frame_start .. frame_end]."""
    if scene is None:
        return []
    if float(getattr(scene, "audio_volume", 1.0)) <= 0.0:
        return []
    check_range = frame_start is not None and frame_end is not None
    if check_range:
        seg_s = float(frame_start)
        seg_e_excl = float(frame_end) + 1.0
    result = []
    for strip in _vse_strips(scene):
        if getattr(strip, "type", "") != "SOUND":
            continue
        if getattr(strip, "mute", False) or _strip_channel_muted(scene, strip):
            continue
        if float(getattr(strip, "volume", 1.0)) <= 0.0:
            continue
        if getattr(strip, "sound", None) is None:
            continue
        if check_range:
            st_start, st_end = _strip_bounds(strip)
            if st_end <= seg_s or st_start >= seg_e_excl:
                continue
        result.append(strip)
    return result


def scene_has_audible_vse_audio(scene):
    """Return True when scene has at least one unmuted, audible SOUND strip in VSE."""
    return bool(_audible_vse_sound_strips(scene))


def _wav_has_audible_signal(wav_path, min_peak=16, head_skip_frames=2048):
    """Return True when a 16-bit PCM WAV contains non-trivial audio beyond the initial mixdown block."""
    if not wav_path or not os.path.isfile(wav_path) or os.path.getsize(wav_path) <= 44:
        return False
    try:
        with wave.open(wav_path, "rb") as stream:
            sampwidth = stream.getsampwidth()
            nchannels = max(1, int(stream.getnchannels()))
            nframes = int(stream.getnframes())
            if nframes <= 0:
                return False
            if sampwidth != 2:
                return os.path.getsize(wav_path) > 44
            raw = stream.readframes(nframes)
    except Exception:
        return False
    samples = array.array("h")
    usable = len(raw) - (len(raw) % 2)
    if usable <= 0:
        return False
    samples.frombytes(raw[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    offset = head_skip_frames * nchannels if nframes > head_skip_frames + 512 else 0
    tail = memoryview(samples)[offset:]
    if not tail:
        return False
    peak = max(abs(min(tail)), abs(max(tail)))
    return peak >= int(min_peak)


def _resolve_sound_strip_source(strip, frames_dir, idx):
    """Return a readable filesystem path for a VSE SOUND strip, unpacking packed audio if needed."""
    sound = getattr(strip, "sound", None)
    if sound is None:
        return None
    filepath = getattr(sound, "filepath", "") or ""
    if filepath:
        abs_path = bpy.path.abspath(filepath)
        if abs_path and os.path.isfile(abs_path):
            return abs_path
    packed = getattr(sound, "packed_file", None)
    data = getattr(packed, "data", None) if packed is not None else None
    if data:
        ext = os.path.splitext(filepath)[1] or ".bin"
        temp_path = os.path.join(frames_dir, "_vse_packed_{0}{1}".format(int(idx), ext))
        try:
            with open(temp_path, "wb") as stream:
                stream.write(data)
            if os.path.isfile(temp_path) and os.path.getsize(temp_path) > 0:
                return temp_path
        except OSError:
            return None
    return None


def _export_segment_audio_via_ffmpeg(scene, frames_dir, frame_start, frame_end, fps=None):
    """Mix VSE SOUND strips directly with bundled ffmpeg when Blender sound.mixdown stalls into silence."""
    strips = _audible_vse_sound_strips(scene, frame_start=frame_start, frame_end=frame_end)
    if not strips:
        return None
    sources = []
    for idx, strip in enumerate(strips):
        src_path = _resolve_sound_strip_source(strip, frames_dir, idx)
        if src_path:
            sources.append((strip, src_path))
    if not sources:
        return None

    render = getattr(scene, "render", None)
    fps_base = float(getattr(render, "fps_base", 1.0) or 1.0)
    scene_fps = float(fps) if fps else (float(getattr(render, "fps", 24) or 24) / fps_base)
    if scene_fps <= 0.0:
        scene_fps = 24.0

    seg_s = float(frame_start)
    seg_e_excl = float(frame_end) + 1.0
    seg_dur = max(1.0 / scene_fps, (seg_e_excl - seg_s) / scene_fps)
    scene_vol = float(getattr(scene, "audio_volume", 1.0))

    arguments = ["-y"]
    filter_parts = []
    mix_labels = []
    for idx, (strip, src_path) in enumerate(sources):
        arguments.extend(["-i", src_path])
        st_vis_start, st_vis_end = _strip_bounds(strip)
        ov_start = max(seg_s, st_vis_start)
        ov_end = min(seg_e_excl, st_vis_end)
        raw_start = float(getattr(strip, "frame_start", st_vis_start))
        src_start_sec = max(0.0, (ov_start - raw_start) / scene_fps)
        clip_dur_sec = max(1.0 / scene_fps, (ov_end - ov_start) / scene_fps)
        delay_ms = int(round(max(0.0, (ov_start - seg_s) / scene_fps) * 1000.0))
        gain = max(0.0, float(getattr(strip, "volume", 1.0)) * scene_vol)

        label = "s{0}".format(idx)
        chain = (
            "[{0}:a]atrim=start={1:.6f}:duration={2:.6f},asetpts=PTS-STARTPTS,"
            "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            "volume={3:.6f}"
        ).format(idx, src_start_sec, clip_dur_sec, gain)
        if delay_ms > 0:
            chain += ",adelay={0}|{0}".format(delay_ms)
        chain += "[{0}]".format(label)
        filter_parts.append(chain)
        mix_labels.append("[{0}]".format(label))

    if len(mix_labels) == 1:
        filter_parts.append(
            "{0}apad=whole_dur={1:.6f},atrim=0:{1:.6f}[aout]".format(mix_labels[0], seg_dur)
        )
    else:
        filter_parts.append(
            "{0}amix=inputs={1}:duration=longest:normalize=0,"
            "apad=whole_dur={2:.6f},atrim=0:{2:.6f}[aout]".format(
                "".join(mix_labels), len(mix_labels), seg_dur
            )
        )

    out_wav = os.path.join(frames_dir, "audio_ffmpeg.wav")
    if os.path.exists(out_wav):
        try:
            os.unlink(out_wav)
        except OSError:
            pass
    arguments.extend(
        [
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            "[aout]",
            "-c:a",
            "pcm_s16le",
            "-ar",
            "48000",
            "-ac",
            "2",
            out_wav,
        ]
    )
    try:
        upload_bridge.run_ffmpeg(arguments, output_path=out_wav)
    except Exception:
        return None
    if os.path.isfile(out_wav) and os.path.getsize(out_wav) > 44:
        return out_wav
    return None


def _export_segment_audio_wav(scene, frames_dir, frame_start=None, frame_end=None, fps=None):
    """Mix down VSE audio for [frame_start .. frame_end] to WAV, falling back to ffmpeg if silent."""
    if not getattr(scene, "jimeng_include_audio", True):
        return None
    if not scene_has_audible_vse_audio(scene):
        return None
    start_i = int(scene.frame_start if frame_start is None else frame_start)
    end_i = int(scene.frame_end if frame_end is None else frame_end)
    overlapping = _audible_vse_sound_strips(scene, frame_start=start_i, frame_end=end_i)

    audio_path = os.path.join(frames_dir, "audio.wav")
    if os.path.exists(audio_path):
        try:
            os.unlink(audio_path)
        except OSError:
            pass
    mixdown_ok = False
    prev_use_audio = getattr(scene, "use_audio", None)
    try:
        # Ensure VSE audio is unmuted during mixdown regardless of Blender 4.x/5.x inversion.
        if prev_use_audio is not None:
            scene.use_audio = _use_audio_enabled_value()
        bpy.ops.sound.mixdown(
            filepath=audio_path,
            relative_path=False,
            check_existing=False,
            container="WAV",
            codec="PCM",
            format="S16",
        )
        mixdown_ok = os.path.isfile(audio_path) and os.path.getsize(audio_path) > 44
    except Exception:
        mixdown_ok = False
    finally:
        if prev_use_audio is not None:
            try:
                scene.use_audio = prev_use_audio
            except Exception:
                pass

    if mixdown_ok and (not overlapping or _wav_has_audible_signal(audio_path)):
        return audio_path
    if overlapping:
        fallback_wav = _export_segment_audio_via_ffmpeg(scene, frames_dir, start_i, end_i, fps=fps)
        if fallback_wav:
            return fallback_wav
    return audio_path if mixdown_ok else None


def _image_sequence_to_mp4(frames_dir, output_path, fps, start_frame, audio_path=None, end_frame=None):
    frame_count = _validate_rendered_frames(frames_dir, start_frame, end_frame=end_frame)
    fps_value = int(fps) or 24
    video_duration = float(frame_count) / float(fps_value)

    input_pattern = os.path.join(frames_dir, "frame_%04d.png")
    has_audio = bool(audio_path and os.path.isfile(audio_path) and os.path.getsize(audio_path) > 44)
    arguments = [
        "-y",
        "-framerate",
        str(fps_value),
        "-start_number",
        str(int(start_frame)),
        "-i",
        input_pattern,
    ]
    if has_audio:
        arguments.extend(["-i", audio_path])
    arguments.extend(
        [
            "-vf",
            "scale=trunc(iw/2)*2:trunc(ih/2)*2:out_range=tv,format=yuv420p",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-color_range",
            "tv",
            "-tag:v",
            "avc1",
        ]
    )
    if has_audio:
        arguments.extend(
            [
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-af",
                "apad=whole_dur={0:.6f}".format(video_duration),
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-shortest",
            ]
        )
    arguments.extend(
        [
            "-movflags",
            "+faststart",
            output_path,
        ]
    )
    try:
        upload_bridge.run_ffmpeg(arguments, output_path=output_path)
    except upload_bridge.UploadError as exc:
        raise ViewportRenderError(str(exc))

    if not os.path.exists(output_path) or os.path.getsize(output_path) <= 0:
        raise ViewportRenderError("MP4 conversion did not create a valid file: {0}".format(output_path))
    if end_frame is not None:
        expected_frames = max(1, int(end_frame) - int(start_frame) + 1)
        encoded_frames = _mp4_video_frame_count(output_path)
        if expected_frames > 1 and encoded_frames is not None and encoded_frames < expected_frames:
            raise ViewportRenderError(
                "Encoded MP4 has only {0}/{1} video frames: {2}".format(
                    encoded_frames, expected_frames, output_path
                )
            )
    return output_path


def _set_attr(obj, attr, value):
    if obj is not None and hasattr(obj, attr):
        try:
            setattr(obj, attr, value)
        except Exception:
            pass


def _set_first_supported_attr(obj, attr, values):
    if obj is None or not hasattr(obj, attr):
        return None
    for value in values:
        try:
            setattr(obj, attr, value)
            return value
        except Exception:
            pass
    return None


def _material_preview_context(scene):
    """Find a real viewport for shader/HDRI rendering, preferring the caller."""
    context = bpy.context
    windows = list(context.window_manager.windows)
    if context.window in windows:
        windows.remove(context.window)
        windows.insert(0, context.window)
    for window in windows:
        if window.scene != scene:
            continue
        areas = list(window.screen.areas)
        if context.area in areas:
            areas.remove(context.area)
            areas.insert(0, context.area)
        for area in areas:
            if area.type != "VIEW_3D":
                continue
            region = next((item for item in area.regions if item.type == "WINDOW"), None)
            if region is not None and area.spaces.active.region_3d is not None:
                return {"window": window, "area": area, "region": region}
    raise ViewportRenderError("Material preview export requires an open Blender 3D Viewport.")


@contextmanager
def _material_preview_view(scene, camera):
    override = _material_preview_context(scene)
    space = override["area"].spaces.active
    shading = space.shading
    region_3d = space.region_3d
    # Snapshot only the state we change; preserve the user's HDRI, rotation,
    # intensity and material-preview lighting instead of substituting STUDIO.
    changes = [
        (scene.render, "engine", scene.render.engine),
        (shading, "type", shading.type),
        (shading, "use_scene_world", shading.use_scene_world),
        (shading, "use_scene_lights", shading.use_scene_lights),
        (space, "use_local_camera", space.use_local_camera),
        (space, "camera", space.camera),
        (space.overlay, "show_overlays", space.overlay.show_overlays),
        (space, "show_gizmo", space.show_gizmo),
        (region_3d, "view_perspective", region_3d.view_perspective),
    ]
    was_rendered = shading.type == "RENDERED"
    try:
        # EEVEE was renamed in 4.2 and again in 5.0. Never silently fall back
        # to Workbench: it does not evaluate the material's shader graph.
        engine = _set_first_supported_attr(scene.render, "engine", ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"))
        if engine is None:
            raise ViewportRenderError("No EEVEE engine is available for material preview export.")
        shading.type = "MATERIAL"
        if was_rendered:
            shading.use_scene_world = shading.use_scene_world_render
            shading.use_scene_lights = shading.use_scene_lights_render
        space.use_local_camera = True
        space.camera = camera
        region_3d.view_perspective = "CAMERA"
        space.overlay.show_overlays = False
        space.show_gizmo = False
        with bpy.context.temp_override(**override):
            yield
    finally:
        for obj, attr, value in reversed(changes):
            _set_attr(obj, attr, value)


def render_preview_movie(scene, config=None, frame_range=None, output_path=None):
    config = config or dcc_config.fallback_config()
    camera = _camera(scene)
    if frame_range is not None:
        frame_start, frame_end = int(frame_range[0]), int(frame_range[1])
        if frame_start > frame_end:
            raise ViewportRenderError("Frame Start must be less than or equal to Frame End.")
    else:
        frame_start, frame_end = _frame_range(scene)
    width, height = _resolution(scene, config)
    fps = int(dcc_config.video_protocol(config).get("fps") or dcc_config.DEFAULT_FPS)
    preview_mode = preview_mode_for_scene(scene)
    if output_path:
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    else:
        output_path = _output_path(scene, camera, preview_mode)
    frames_dir = _frame_sequence_dir(output_path)

    render = scene.render
    image_settings = render.image_settings
    ffmpeg = getattr(render, "ffmpeg", None)
    display = scene.display
    shading = getattr(display, "shading", None)

    previous = {
        "camera": scene.camera,
        "frame_current": scene.frame_current,
        "frame_start": scene.frame_start,
        "frame_end": scene.frame_end,
        "frame_step": getattr(scene, "frame_step", 1),
        "use_preview_range": getattr(scene, "use_preview_range", False),
        "engine": render.engine,
        "filepath": render.filepath,
        "resolution_x": render.resolution_x,
        "resolution_y": render.resolution_y,
        "resolution_percentage": render.resolution_percentage,
        "use_file_extension": getattr(render, "use_file_extension", True),
        "use_overwrite": getattr(render, "use_overwrite", True),
        "use_placeholder": getattr(render, "use_placeholder", False),
        "use_multiview": getattr(render, "use_multiview", False),
        "media_type": getattr(image_settings, "media_type", None),
        "file_format": image_settings.file_format,
        "shading_color_type": getattr(shading, "color_type", None),
        "shading_single_color": getattr(shading, "single_color", None),
        "shading_light": getattr(shading, "light", None),
        "shading_show_xray": getattr(shading, "show_xray", None),
    }
    if ffmpeg:
        previous.update(
            {
                "ffmpeg_format": getattr(ffmpeg, "format", None),
                "ffmpeg_codec": getattr(ffmpeg, "codec", None),
                "ffmpeg_crf": getattr(ffmpeg, "constant_rate_factor", None),
                "ffmpeg_audio_codec": getattr(ffmpeg, "audio_codec", None),
            }
        )

    audio_path = None
    try:
        scene.camera = camera
        scene.frame_start = frame_start
        scene.frame_end = frame_end
        _set_attr(scene, "frame_step", 1)
        _set_attr(scene, "use_preview_range", False)
        scene.frame_set(frame_start)
        render.filepath = os.path.join(frames_dir, "frame_")
        render.resolution_x = width
        render.resolution_y = height
        render.resolution_percentage = 100
        _set_attr(render, "use_file_extension", True)
        _set_attr(render, "use_overwrite", True)
        _set_attr(render, "use_placeholder", False)
        _set_attr(render, "use_multiview", False)
        if previous["media_type"] is not None:
            _set_attr(image_settings, "media_type", "IMAGE")
        image_settings.file_format = "PNG"

        if preview_mode == "material":
            with _material_preview_view(scene, camera):
                bpy.ops.render.opengl(animation=True, view_context=True)
        else:
            render.engine = "BLENDER_WORKBENCH"
            _set_attr(shading, "color_type", "SINGLE")
            _set_attr(shading, "single_color", (0.78, 0.78, 0.78))
            _set_attr(shading, "light", "STUDIO")
            _set_attr(shading, "show_xray", False)
            bpy.ops.render.opengl(animation=True, view_context=False)
        audio_path = _export_segment_audio_wav(
            scene,
            frames_dir,
            frame_start=frame_start,
            frame_end=frame_end,
            fps=fps,
        )
    except Exception as exc:
        raise ViewportRenderError("Blender viewport render failed: {0}".format(exc))
    finally:
        scene.camera = previous["camera"]
        scene.frame_start = previous["frame_start"]
        scene.frame_end = previous["frame_end"]
        _set_attr(scene, "frame_step", previous["frame_step"])
        _set_attr(scene, "use_preview_range", previous["use_preview_range"])
        scene.frame_set(previous["frame_current"])
        render.engine = previous["engine"]
        render.filepath = previous["filepath"]
        render.resolution_x = previous["resolution_x"]
        render.resolution_y = previous["resolution_y"]
        render.resolution_percentage = previous["resolution_percentage"]
        _set_attr(render, "use_file_extension", previous["use_file_extension"])
        _set_attr(render, "use_overwrite", previous["use_overwrite"])
        _set_attr(render, "use_placeholder", previous["use_placeholder"])
        _set_attr(render, "use_multiview", previous["use_multiview"])
        if previous["media_type"] is not None:
            _set_attr(image_settings, "media_type", previous["media_type"])
        _set_attr(image_settings, "file_format", previous["file_format"])
        if ffmpeg:
            _set_attr(ffmpeg, "format", previous.get("ffmpeg_format"))
            _set_attr(ffmpeg, "codec", previous.get("ffmpeg_codec"))
            _set_attr(ffmpeg, "constant_rate_factor", previous.get("ffmpeg_crf"))
            _set_attr(ffmpeg, "audio_codec", previous.get("ffmpeg_audio_codec"))
        _set_attr(shading, "color_type", previous["shading_color_type"])
        _set_attr(shading, "single_color", previous["shading_single_color"])
        _set_attr(shading, "light", previous["shading_light"])
        _set_attr(shading, "show_xray", previous["shading_show_xray"])

    try:
        return _image_sequence_to_mp4(
            frames_dir,
            output_path,
            fps,
            frame_start,
            audio_path=audio_path,
            end_frame=frame_end,
        )
    finally:
        try:
            shutil.rmtree(frames_dir)
        except Exception:
            pass


def render_white_model_movie(scene, config=None):
    return render_preview_movie(scene, config)
