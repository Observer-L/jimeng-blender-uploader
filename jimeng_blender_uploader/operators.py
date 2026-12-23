"""Blender operators for the Jimeng/Dreamina uploader add-on."""

from __future__ import annotations

import json
import math
import os
import threading
import traceback
import webbrowser

import bpy
from mathutils import Euler, Quaternion

from . import canvas_cli, dcc_config, settings, state, upload_bridge, variant, viewport_render


_FRAME_RANGE_SYNC_DEPTH = 0
_CLI_CANVAS_CACHE = []


def get_cached_cli_canvases():
    return list(_CLI_CANVAS_CACHE)


def set_cached_cli_canvases(items):
    global _CLI_CANVAS_CACHE
    _CLI_CANVAS_CACHE = list(items or [])


def cli_canvas_display_name(project_id):
    pid = str(project_id or "").strip().lower()
    for item in _CLI_CANVAS_CACHE:
        if str(item.get("project_id") or "").strip().lower() == pid:
            return str(item.get("name") or pid[:8])
    return pid[:8] if pid else ""


def frame_range_syncing():
    return _FRAME_RANGE_SYNC_DEPTH > 0


def _set_frame_range_from_source(scene, start, end, initialized=True):
    global _FRAME_RANGE_SYNC_DEPTH
    _FRAME_RANGE_SYNC_DEPTH += 1
    try:
        if int(getattr(scene, "jimeng_frame_start", 0) or 0) != int(start):
            scene.jimeng_frame_start = int(start)
        if int(getattr(scene, "jimeng_frame_end", 0) or 0) != int(end):
            scene.jimeng_frame_end = int(end)
        if initialized and not getattr(scene, "jimeng_frame_range_initialized", False):
            scene.jimeng_frame_range_initialized = True
    finally:
        _FRAME_RANGE_SYNC_DEPTH -= 1


def _set_split_range_from_source(scene, start, end, initialized=True):
    global _FRAME_RANGE_SYNC_DEPTH
    _FRAME_RANGE_SYNC_DEPTH += 1
    try:
        if int(getattr(scene, "jimeng_split_start", 0) or 0) != int(start):
            scene.jimeng_split_start = int(start)
        if int(getattr(scene, "jimeng_split_end", 0) or 0) != int(end):
            scene.jimeng_split_end = int(end)
        if initialized and not getattr(scene, "jimeng_split_range_initialized", False):
            scene.jimeng_split_range_initialized = True
    finally:
        _FRAME_RANGE_SYNC_DEPTH -= 1


def _append_status(scene, stage, state, message):
    line = "[{0}] {1}: {2}".format(stage, state, message)
    scene.jimeng_status = line
    detail = getattr(scene, "jimeng_status_detail", "")
    lines = [item for item in detail.splitlines() if item.strip()]
    lines.append(line)
    scene.jimeng_status_detail = "\n".join(lines[-8:])
    return line


def _set_task(scene, task_state, message="", error=""):
    state.set_task(scene, task_state, message, error)


def _clear_run_status(scene):
    scene.jimeng_status = "Ready."
    scene.jimeng_status_detail = ""
    _set_task(scene, "IDLE", "", "")


def _friendly_error(scene, exc, stage):
    message = str(exc).strip()
    if "shorter than DCC min_frame_num" in message:
        return variant.text(
            "min_frames_hint",
            count=min_frame_limit(scene),
            seconds=dcc_config.DEFAULT_MIN_DURATION_SECONDS,
        )
    if "Frame range exceeds selected camera max frames" in message:
        return variant.text("error_frame_range", count=effective_frame_limit(scene))
    if isinstance(exc, dcc_config.DccConfigError):
        if "Exported file is too large" in message:
            return variant.text("error_file_size", size=scene.jimeng_dcc_file_size_label)
        if "shorter than DCC min_frame_num" in message:
            return variant.text(
                "min_frames_hint",
                count=min_frame_limit(scene),
                seconds=dcc_config.DEFAULT_MIN_DURATION_SECONDS,
            )
        if "Frame range exceeds" in message:
            return variant.text("error_frame_range", count=effective_frame_limit(scene))
        return variant.text("error_existing", reason=message)

    if stage == "config":
        return variant.text("error_config", reason=message)
    elif stage == "bridge":
        return variant.text("error_bridge", reason=message)
    elif stage == "existing":
        return variant.text("error_existing", reason=message)
    return variant.text("error_render", reason=message)


def _camera_key(scene):
    camera = getattr(scene, "jimeng_camera", None)
    if not camera:
        return ""
    return getattr(camera, "name_full", None) or getattr(camera, "name", "")


def _camera_cache(scene):
    try:
        import json

        data = json.loads(getattr(scene, "jimeng_camera_cache_json", "") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _store_camera_cache(scene):
    key = _camera_key(scene)
    if not key:
        return
    import json

    cache = _camera_cache(scene)
    cache[key] = {
        "redirect_url": scene.jimeng_redirect_url,
    }
    scene.jimeng_camera_cache_json = json.dumps(cache, ensure_ascii=False)


def _compact_file_size(size):
    try:
        value = int(size)
    except Exception:
        value = dcc_config.DEFAULT_FILE_SIZE
    if value > 0 and value % (1024 * 1024) == 0:
        if getattr(variant, "LANGUAGE", "") == "en_us":
            return "{0} MB".format(value // (1024 * 1024))
        return "{0}M".format(value // (1024 * 1024))
    return dcc_config.format_bytes(value)


def update_dcc_protocol_properties(scene, config=None):
    config = config or dcc_config.fetch_dcc_protocol_config(settings.DEFAULT_TARGET_URL)
    protocol = dcc_config.video_protocol(config)
    scene.jimeng_dcc_fps = int(protocol.get("fps") or dcc_config.DEFAULT_FPS)
    scene.jimeng_dcc_container_format = str(
        protocol.get("container_format") or dcc_config.DEFAULT_CONTAINER_FORMAT
    )
    scene.jimeng_dcc_codec = str(protocol.get("codec") or dcc_config.DEFAULT_CODEC)
    scene.jimeng_dcc_file_size_label = _compact_file_size(
        protocol.get("file_size") or dcc_config.DEFAULT_FILE_SIZE
    )
    scene.jimeng_dcc_min_frame_num = int(
        protocol.get("min_frame_num") or dcc_config.DEFAULT_MIN_FRAME_NUM
    )
    scene.jimeng_dcc_max_frame_num = int(
        protocol.get("max_frame_num") or dcc_config.DEFAULT_DURATION * dcc_config.DEFAULT_FPS
    )
    try:
        clamp_frame_range(scene)
        clamp_split_chunk_frames(scene)
    except Exception:
        pass
    return config


def ensure_frame_range_properties(scene):
    if not getattr(scene, "jimeng_frame_range_initialized", False):
        _set_frame_range_from_source(scene, int(scene.frame_start), int(scene.frame_end))


def ensure_split_range_properties(scene):
    if not getattr(scene, "jimeng_split_range_initialized", False):
        start, end = selected_camera_frame_range(scene)
        _set_split_range_from_source(scene, int(start), int(end))


def ensure_default_camera(scene):
    """Default jimeng_camera to the active scene.camera (or first scene camera) when unset."""
    current = getattr(scene, "jimeng_camera", None)
    if current is not None and getattr(current, "type", None) == "CAMERA":
        return current
    active = getattr(scene, "camera", None)
    if active is not None and getattr(active, "type", None) == "CAMERA":
        scene.jimeng_camera = active
        return active
    for obj in getattr(scene, "objects", ()) or ():
        if getattr(obj, "type", None) == "CAMERA":
            scene.jimeng_camera = obj
            return obj
    return None


def initialize_scene_defaults(scene):
    ensure_default_camera(scene)
    scene.jimeng_resolution = dcc_config.DEFAULT_RESOLUTION_KEY
    scene.jimeng_frame_range_manual = False
    scene.jimeng_frame_range_initialized = False
    scene.jimeng_split_range_manual = False
    scene.jimeng_split_range_initialized = False
    scene.jimeng_split_chunk_frames = protocol_frame_limit(scene)
    sync_selected_camera_export_parameters(scene, sync_frame_range=True)


_CUSTOM_RENDER_WIDTH_KEYS = (
    "render_resolution_x",
    "renderResolutionX",
    "export_resolution_x",
    "exportResolutionX",
    "resolution_x",
    "resolutionX",
    "render_width",
    "renderWidth",
    "export_width",
    "exportWidth",
    "output_width",
    "outputWidth",
    "width",
)
_CUSTOM_RENDER_HEIGHT_KEYS = (
    "render_resolution_y",
    "renderResolutionY",
    "export_resolution_y",
    "exportResolutionY",
    "resolution_y",
    "resolutionY",
    "render_height",
    "renderHeight",
    "export_height",
    "exportHeight",
    "output_height",
    "outputHeight",
    "height",
)
_CUSTOM_RENDER_PERCENTAGE_KEYS = (
    "render_resolution_percentage",
    "renderResolutionPercentage",
    "export_resolution_percentage",
    "exportResolutionPercentage",
    "resolution_percentage",
    "resolutionPercentage",
    "resolution_percent",
    "resolutionPercent",
    "render_percent",
    "renderPercent",
    "export_percent",
    "exportPercent",
    "percentage",
    "percent",
)
_CUSTOM_RENDER_SIZE_KEYS = (
    "render_resolution",
    "renderResolution",
    "export_resolution",
    "exportResolution",
    "output_resolution",
    "outputResolution",
    "render_size",
    "renderSize",
    "export_size",
    "exportSize",
    "size",
    "resolution",
)
_CUSTOM_RENDER_GROUP_KEYS = (
    "render",
    "render_settings",
    "renderSettings",
    "export",
    "export_settings",
    "exportSettings",
    "output",
    "output_settings",
    "outputSettings",
)


def _coerce_number(value):
    try:
        parsed = float(value)
    except Exception:
        return None
    return parsed if parsed > 0 else None


def _mapping_export_number(mapping, keys):
    if mapping is None:
        return None
    lookup = {key.lower() for key in keys}
    try:
        actual_keys = mapping.keys()
    except Exception:
        return None
    for actual_key in actual_keys:
        if str(actual_key).lower() not in lookup:
            continue
        try:
            value = mapping.get(actual_key)
        except Exception:
            continue
        parsed = _coerce_number(value)
        if parsed is not None:
            return parsed
    return None


def _custom_export_number(target, keys):
    direct = _mapping_export_number(target, keys)
    if direct is not None:
        return direct

    group_lookup = {key.lower() for key in _CUSTOM_RENDER_GROUP_KEYS}
    try:
        actual_keys = target.keys()
    except Exception:
        actual_keys = []
    for actual_key in actual_keys:
        if str(actual_key).lower() not in group_lookup:
            continue
        try:
            nested = target.get(actual_key)
        except Exception:
            continue
        nested_value = _mapping_export_number(nested, keys)
        if nested_value is not None:
            return nested_value

    for key in keys:
        try:
            parsed = _coerce_number(getattr(target, key))
        except Exception:
            parsed = None
        if parsed is not None:
            return parsed
    return None


def _coerce_size(value):
    if isinstance(value, str):
        normalized = value.lower().replace("*", "x").replace(",", "x")
        parts = [part.strip() for part in normalized.split("x") if part.strip()]
        if len(parts) >= 2:
            width = _coerce_number(parts[0])
            height = _coerce_number(parts[1])
            if width and height:
                return width, height
        return None

    try:
        if len(value) >= 2:
            width = _coerce_number(value[0])
            height = _coerce_number(value[1])
            if width and height:
                return width, height
    except Exception:
        pass

    width = _mapping_export_number(value, _CUSTOM_RENDER_WIDTH_KEYS)
    height = _mapping_export_number(value, _CUSTOM_RENDER_HEIGHT_KEYS)
    if width and height:
        return width, height
    return None


def _custom_size(target):
    lookup = {key.lower() for key in _CUSTOM_RENDER_SIZE_KEYS}
    try:
        actual_keys = target.keys()
    except Exception:
        actual_keys = []
    for actual_key in actual_keys:
        if str(actual_key).lower() not in lookup:
            continue
        try:
            size = _coerce_size(target.get(actual_key))
        except Exception:
            size = None
        if size:
            return size

    group_lookup = {key.lower() for key in _CUSTOM_RENDER_GROUP_KEYS}
    for actual_key in actual_keys:
        if str(actual_key).lower() not in group_lookup:
            continue
        try:
            nested = target.get(actual_key)
        except Exception:
            continue
        size = _coerce_size(nested)
        if size:
            return size

    width = _custom_export_number(target, _CUSTOM_RENDER_WIDTH_KEYS)
    height = _custom_export_number(target, _CUSTOM_RENDER_HEIGHT_KEYS)
    if width and height:
        return width, height
    return None


def _selected_camera_export_targets(scene):
    camera = getattr(scene, "jimeng_camera", None)
    targets = []
    if camera is not None:
        try:
            for marker in scene.timeline_markers:
                if getattr(marker, "camera", None) == camera:
                    targets.append(marker)
        except Exception:
            pass
        targets.append(camera)
        data = getattr(camera, "data", None)
        if data is not None:
            targets.append(data)
    return targets


def selected_camera_export_parameters(scene):
    render = scene.render
    default_width = int(getattr(render, "resolution_x", 0) or 0)
    default_height = int(getattr(render, "resolution_y", 0) or 0)
    default_percentage = int(getattr(render, "resolution_percentage", 100) or 100)

    for target in _selected_camera_export_targets(scene):
        size = _custom_size(target)
        percentage = _custom_export_number(target, _CUSTOM_RENDER_PERCENTAGE_KEYS)
        if size:
            return int(round(size[0])), int(round(size[1])), int(round(percentage or 100))
        if percentage:
            return default_width, default_height, int(round(percentage))

    return default_width, default_height, default_percentage


def sync_selected_camera_export_parameters(scene, sync_frame_range=None):
    """Refresh UI export parameters from the current Blender scene/camera."""
    changed = False
    width, height, percentage = selected_camera_export_parameters(scene)
    if width > 0 and height > 0:
        width = int(width)
        height = int(height)
        percentage = max(1, int(percentage))
        if int(getattr(scene.render, "resolution_x", 0) or 0) != width:
            scene.render.resolution_x = width
            changed = True
        if int(getattr(scene.render, "resolution_y", 0) or 0) != height:
            scene.render.resolution_y = height
            changed = True
        if int(getattr(scene.render, "resolution_percentage", 0) or 0) != percentage:
            scene.render.resolution_percentage = percentage
            changed = True

    if sync_frame_range is None:
        sync_frame_range = not getattr(scene, "jimeng_frame_range_manual", False)

    if sync_frame_range:
        start, end = selected_camera_frame_range(scene)
        if (
            int(getattr(scene, "jimeng_frame_start", 0) or 0) != int(start)
            or int(getattr(scene, "jimeng_frame_end", 0) or 0) != int(end)
            or not getattr(scene, "jimeng_frame_range_initialized", False)
        ):
            _set_frame_range_from_source(scene, start, end)
            changed = True
    else:
        ensure_frame_range_properties(scene)

    before_clamp = (
        int(getattr(scene, "jimeng_frame_start", 0) or 0),
        int(getattr(scene, "jimeng_frame_end", 0) or 0),
    )
    clamped_start, clamped_end = clamp_frame_range(scene)
    if (clamped_start, clamped_end) != before_clamp:
        changed = True

    sync_split = bool(sync_frame_range) or not getattr(scene, "jimeng_split_range_manual", False)
    if sync_split:
        s_start, s_end = selected_camera_frame_range(scene)
        if (
            int(getattr(scene, "jimeng_split_start", 0) or 0) != int(s_start)
            or int(getattr(scene, "jimeng_split_end", 0) or 0) != int(s_end)
            or not getattr(scene, "jimeng_split_range_initialized", False)
        ):
            _set_split_range_from_source(scene, s_start, s_end)
            changed = True
    else:
        ensure_split_range_properties(scene)
    clamp_split_range(scene)
    clamp_split_chunk_frames(scene)
    return changed


def selected_frame_range(scene):
    ensure_frame_range_properties(scene)
    frame_start = int(scene.jimeng_frame_start)
    frame_end = int(scene.jimeng_frame_end)
    if frame_start > frame_end:
        raise ValueError("Frame Start must be less than or equal to Frame End.")
    frame_count = frame_end - frame_start + 1
    limit = effective_frame_limit(scene)
    if frame_count > limit:
        raise ValueError(
            "Frame range exceeds selected camera max frames: {0} > {1}".format(
                frame_count,
                limit,
            )
        )
    return frame_start, frame_end


_CUSTOM_FRAME_START_KEYS = (
    "frame_start",
    "start_frame",
    "startFrame",
    "shot_start",
    "shotStart",
    "shot_frame_start",
)
_CUSTOM_FRAME_END_KEYS = (
    "frame_end",
    "end_frame",
    "endFrame",
    "shot_end",
    "shotEnd",
    "shot_frame_end",
)


def _custom_number(target, keys):
    if target is None:
        return None
    lookup = {key.lower(): key for key in keys}
    try:
        for actual_key in target.keys():
            expected = lookup.get(str(actual_key).lower())
            if expected:
                value = target.get(actual_key)
                return float(value)
    except Exception:
        pass
    for key in keys:
        try:
            if hasattr(target, key):
                return float(getattr(target, key))
        except Exception:
            pass
    return None


def _custom_frame_range(target):
    start = _custom_number(target, _CUSTOM_FRAME_START_KEYS)
    end = _custom_number(target, _CUSTOM_FRAME_END_KEYS)
    if start is None or end is None:
        return None
    if start > end:
        start, end = end, start
    return int(round(start)), int(round(end))


def _timeline_marker_frame_range(scene, camera):
    if camera is None:
        return None
    try:
        markers = sorted(scene.timeline_markers, key=lambda marker: int(marker.frame))
    except Exception:
        return None

    ranges = []
    for index, marker in enumerate(markers):
        if getattr(marker, "camera", None) != camera:
            continue
        start = int(marker.frame)
        if index + 1 < len(markers):
            end = int(markers[index + 1].frame) - 1
        else:
            end = int(scene.frame_end)
        if end >= start:
            ranges.append((start, end))

    if not ranges:
        return None
    return min(item[0] for item in ranges), max(item[1] for item in ranges)


def selected_camera_frame_range(scene):
    camera = getattr(scene, "jimeng_camera", None)
    targets = [camera, getattr(camera, "data", None) if camera else None]

    for target in targets:
        custom_range = _custom_frame_range(target)
        if custom_range:
            return custom_range

    marker_range = _timeline_marker_frame_range(scene, camera)
    if marker_range:
        return marker_range

    return int(scene.frame_start), int(scene.frame_end)


def selected_camera_frame_count(scene):
    start, end = selected_camera_frame_range(scene)
    return max(1, int(end) - int(start) + 1)


def protocol_frame_limit(scene):
    protocol_limit = int(
        getattr(scene, "jimeng_dcc_max_frame_num", 0)
        or dcc_config.DEFAULT_DURATION * dcc_config.DEFAULT_FPS
    )
    if protocol_limit <= 0:
        protocol_limit = dcc_config.DEFAULT_DURATION * dcc_config.DEFAULT_FPS
    return max(1, protocol_limit)


def min_frame_limit(scene):
    try:
        value = int(getattr(scene, "jimeng_dcc_min_frame_num", 0) or 0)
    except Exception:
        value = 0
    return max(1, value or dcc_config.DEFAULT_MIN_FRAME_NUM)


def selected_ui_frame_count(scene):
    try:
        start = int(getattr(scene, "jimeng_frame_start", scene.frame_start))
        end = int(getattr(scene, "jimeng_frame_end", scene.frame_end))
    except Exception:
        return 0
    return max(0, end - start + 1)


def selected_ui_frame_range_too_short(scene):
    return selected_ui_frame_count(scene) < min_frame_limit(scene)


def effective_frame_limit(scene):
    protocol_limit = protocol_frame_limit(scene)
    return max(1, min(protocol_limit, selected_camera_frame_count(scene)))


def frame_limit_label(scene):
    return str(protocol_frame_limit(scene))


def clamp_frame_range(scene):
    start = int(getattr(scene, "jimeng_frame_start", scene.frame_start))
    end = int(getattr(scene, "jimeng_frame_end", scene.frame_end))
    if start > end:
        end = start

    limit = effective_frame_limit(scene)
    if end - start + 1 > limit:
        end = start + limit - 1
    if (
        int(getattr(scene, "jimeng_frame_start", 0) or 0) != start
        or int(getattr(scene, "jimeng_frame_end", 0) or 0) != end
    ):
        _set_frame_range_from_source(scene, start, end, initialized=False)
    return start, end


def clamp_split_range(scene):
    start = int(getattr(scene, "jimeng_split_start", scene.frame_start))
    end = int(getattr(scene, "jimeng_split_end", scene.frame_end))
    if start > end:
        end = start
    if (
        int(getattr(scene, "jimeng_split_start", 0) or 0) != start
        or int(getattr(scene, "jimeng_split_end", 0) or 0) != end
    ):
        _set_split_range_from_source(scene, start, end, initialized=False)
    return start, end


def clamp_split_chunk_frames(scene):
    max_f = protocol_frame_limit(scene)
    min_f = min_frame_limit(scene)
    cur = int(getattr(scene, "jimeng_split_chunk_frames", max_f) or max_f)
    clamped = max(1, min(cur, max_f))
    if max_f >= min_f:
        clamped = max(min_f, clamped)
    if int(getattr(scene, "jimeng_split_chunk_frames", 0) or 0) != clamped:
        scene.jimeng_split_chunk_frames = clamped
    return clamped


def _apply_segment_overlap(segments, total_start, total_end, overlap_frames):
    ov = max(0, int(overlap_frames))
    if ov <= 0 or len(segments) <= 1:
        return [(idx, s, e) for idx, (s, e) in enumerate(segments, start=1)]
    pad_prev = ov // 2
    pad_next = ov - pad_prev
    count = len(segments)
    result = []
    for i, (s, e) in enumerate(segments):
        ns = max(int(total_start), s - pad_next) if i > 0 else s
        ne = min(int(total_end), e + pad_prev) if i < count - 1 else e
        result.append((i + 1, ns, ne))
    return result


def compute_split_segments(start_frame, end_frame, chunk_frames, max_frames, min_frames, overlap_frames=0):
    start = int(start_frame)
    end = int(end_frame)
    if end < start:
        end = start
    max_f = max(1, int(max_frames))
    min_f = max(1, int(min_frames))
    eff_chunk = max(1, min(int(chunk_frames), max_f))
    if max_f >= min_f:
        eff_chunk = max(min_f, eff_chunk)

    total = end - start + 1
    if total <= max_f and total <= eff_chunk:
        return [(1, start, end)]

    ov = max(0, min(int(overlap_frames), max(0, max_f - 2)))
    if ov > 0:
        core_chunk = max(1, eff_chunk - ov)
        if max_f >= min_f:
            core_chunk = max(1, min(core_chunk, max_f - ov))
    else:
        core_chunk = eff_chunk

    segments = []
    cur = start
    while cur <= end:
        seg_end = min(end, cur + core_chunk - 1)
        segments.append((cur, seg_end))
        cur = seg_end + 1

    if len(segments) >= 2:
        pad_prev = ov // 2
        pad_next = ov - pad_prev
        last_s, last_e = segments[-1]
        last_len_with_ov = (last_e - last_s + 1) + pad_next
        if last_len_with_ov < min_f:
            need = min_f - last_len_with_ov
            prev_s, prev_e = segments[-2]
            prev_pad = (pad_next if len(segments) >= 3 else 0) + pad_prev
            if (prev_e - prev_s + 1) + prev_pad - need >= min_f:
                segments[-2] = (prev_s, prev_e - need)
                segments[-1] = (last_s - need, last_e)

    return _apply_segment_overlap(segments, start, end, ov)


def parse_split_cut_points(text, start_frame, end_frame):
    raw = str(text or "").replace("，", ",").replace("；", ",").replace(";", ",")
    cuts = []
    s_f = int(start_frame)
    e_f = int(end_frame)
    for token in raw.replace(",", " ").split():
        try:
            val = int(token)
        except ValueError:
            continue
        if s_f < val < e_f:
            cuts.append(val)
    return sorted(set(cuts))


def compute_custom_split_segments(start_frame, end_frame, cut_points_text, overlap_frames=0):
    start = int(start_frame)
    end = int(end_frame)
    if end < start:
        end = start
    cuts = parse_split_cut_points(cut_points_text, start, end)
    segments = []
    cur = start
    for c in cuts:
        segments.append((cur, c))
        cur = c + 1
    segments.append((cur, end))
    return _apply_segment_overlap(segments, start, end, overlap_frames)


def validate_split_segments(segments, max_frames, min_frames):
    max_f = max(1, int(max_frames))
    min_f = max(1, int(min_frames))
    for idx, s, e in segments:
        cnt = int(e) - int(s) + 1
        if cnt < min_f:
            return False, "第 {0} 段仅 {1} 帧，少于最小 {2} 帧".format(idx, cnt, min_f)
        if cnt > max_f:
            return False, "第 {0} 段共 {1} 帧，超过上限 {2} 帧，请补充切点或减小重叠".format(idx, cnt, max_f)
    return True, ""


def current_split_segments(scene):
    ensure_split_range_properties(scene)
    start, end = clamp_split_range(scene)
    ov = max(0, int(getattr(scene, "jimeng_split_overlap_frames", 0) or 0))
    if getattr(scene, "jimeng_split_mode", "FIXED") == "CUSTOM":
        return compute_custom_split_segments(
            start,
            end,
            getattr(scene, "jimeng_split_cut_points", ""),
            overlap_frames=ov,
        )
    chunk = clamp_split_chunk_frames(scene)
    return compute_split_segments(start, end, chunk, protocol_frame_limit(scene), min_frame_limit(scene), overlap_frames=ov)


def split_range_too_short(scene):
    ensure_split_range_properties(scene)
    start, end = clamp_split_range(scene)
    return (end - start + 1) < min_frame_limit(scene)


def split_input_signature(scene):
    render = scene.render
    data = {
        "camera": _camera_key(scene),
        "resolution": getattr(scene, "jimeng_resolution", "") or "",
        "split_start": int(getattr(scene, "jimeng_split_start", 0) or 0),
        "split_end": int(getattr(scene, "jimeng_split_end", 0) or 0),
        "split_mode": getattr(scene, "jimeng_split_mode", "FIXED") or "FIXED",
        "split_cut_points": getattr(scene, "jimeng_split_cut_points", "") or "",
        "split_overlap": int(getattr(scene, "jimeng_split_overlap_frames", 0) or 0),
        "split_chunk": int(getattr(scene, "jimeng_split_chunk_frames", 0) or 0),
        "render_resolution_x": int(getattr(render, "resolution_x", 0) or 0),
        "render_resolution_y": int(getattr(render, "resolution_y", 0) or 0),
        "render_resolution_percentage": int(getattr(render, "resolution_percentage", 0) or 0),
        "include_audio": bool(getattr(scene, "jimeng_include_audio", True)),
    }
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def load_split_results(scene):
    try:
        data = json.loads(getattr(scene, "jimeng_split_results_json", "") or "{}")
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    if data.get("signature") != split_input_signature(scene):
        return {}
    return data


def save_split_results(scene, payload):
    try:
        scene.jimeng_split_results_json = json.dumps(payload, ensure_ascii=False)
    except Exception:
        scene.jimeng_split_results_json = "{}"


def _save_scene_config(scene):
    settings.save_config(
        {
            "video_path": bpy.path.abspath(scene.jimeng_video_path),
            "output_dir": bpy.path.abspath(scene.jimeng_output_dir),
        }
    )


def _load_scene_config(scene):
    config = settings.load_config()
    if config.get("video_path"):
        scene.jimeng_video_path = config["video_path"]
    if config.get("output_dir"):
        scene.jimeng_output_dir = config["output_dir"]
    scene.jimeng_resolution = dcc_config.DEFAULT_RESOLUTION_KEY


def _validate_video_path(path):
    path = bpy.path.abspath(path)
    if not path:
        raise ValueError("Choose a video file first.")
    if not os.path.exists(path):
        raise ValueError("Video file does not exist: {0}".format(path))
    _root, ext = os.path.splitext(path)
    if ext.lower() not in settings.SUPPORTED_VIDEO_EXTENSIONS:
        raise ValueError("Unsupported video extension: {0}".format(ext))
    return path, ext.lower()


class JIMENG_OT_load_config(bpy.types.Operator):
    bl_idname = "jimeng.load_config"
    bl_label = "Load Saved Settings"

    def execute(self, context):
        _load_scene_config(context.scene)
        return {"FINISHED"}


class JIMENG_OT_use_scene_frame_range(bpy.types.Operator):
    bl_idname = "jimeng.use_scene_frame_range"
    bl_label = "Use Scene Range"
    bl_description = variant.text("scene_frame_range_tooltip")

    def execute(self, context):
        scene = context.scene
        start, end = selected_camera_frame_range(scene)
        _set_frame_range_from_source(scene, int(start), int(end))
        scene.jimeng_frame_range_manual = False
        start, end = clamp_frame_range(scene)
        scene.jimeng_status = "Frame range synced: {0}-{1}".format(
            start,
            end,
        )
        return {"FINISHED"}


class JIMENG_OT_set_uploader_mode(bpy.types.Operator):
    bl_idname = "jimeng.set_uploader_mode"
    bl_label = "Set Upload Mode"
    bl_description = "Switch Jimeng/Dreamina uploader mode"

    mode: bpy.props.EnumProperty(
        items=(
            ("VIEWPORT", "相机渲染", ""),
            ("EXISTING", "本地上传", ""),
        )
    )

    @classmethod
    def description(cls, _context, properties):
        if getattr(properties, "mode", "") == "VIEWPORT":
            return variant.text("mode_camera")
        if getattr(properties, "mode", "") == "EXISTING":
            return variant.text("mode_local")
        return cls.bl_description

    def execute(self, context):
        context.scene.jimeng_uploader_mode = self.mode
        return {"FINISHED"}


class JIMENG_OT_toggle_default_params(bpy.types.Operator):
    bl_idname = "jimeng.toggle_default_params"
    bl_label = "默认参数"
    bl_description = variant.text("default_params_tooltip")

    def execute(self, context):
        scene = context.scene
        scene.jimeng_default_params_expanded = not scene.jimeng_default_params_expanded
        return {"FINISHED"}


class JIMENG_OT_upload_existing(bpy.types.Operator):
    bl_idname = "jimeng.upload_existing"
    bl_label = "上传至即梦生成"
    bl_description = variant.text("upload_existing_tooltip")

    def execute(self, context):
        scene = context.scene
        stage = "existing"
        try:
            _clear_run_status(scene)
            state.clear_link(scene, reset_task=False)
            _set_task(scene, "RUNNING", "", "")

            stage = "config"
            _append_status(scene, "config", "progress", "Fetching DCC protocol config")
            config = dcc_config.fetch_dcc_protocol_config(settings.DEFAULT_TARGET_URL)
            dcc_config.validate_export_protocol(config)
            update_dcc_protocol_properties(scene, config)
            if config.get("source") == "fallback":
                _append_status(scene, "config", "fallback", config.get("warning") or "Using default DCC protocol")
            else:
                _append_status(scene, "config", "success", "Loaded DCC protocol config")

            video_path, _ext = _validate_video_path(scene.jimeng_video_path)

            stage = "existing"
            _save_scene_config(scene)
            _append_status(scene, "export", "success", "Using local file: {0}".format(video_path))
            video_path = upload_bridge.standardize_mp4(video_path)
            state.clear_link(scene, reset_task=False)
            stage = "bridge"
            _append_status(scene, "bridge", "progress", "Starting local bridge")
            result = upload_bridge.start_local_bridge(
                video_path,
                dcc_config.prompt_for_export(config, ""),
                settings.DEFAULT_TARGET_URL,
                max_file_size=dcc_config.video_protocol(config).get("file_size"),
            )
            scene.jimeng_redirect_url = result.get("redirect_url") or ""
            scene.jimeng_redirect_url_display = scene.jimeng_redirect_url
            scene.jimeng_link_ready = bool(scene.jimeng_redirect_url)
            _append_status(scene, "bridge", "success", "Dreamina link is ready")
            state.mark_link_success(scene)
            self.report({"INFO"}, "Dreamina link is ready.")
            return {"FINISHED"}
        except dcc_config.DccConfigError as exc:
            _append_status(scene, "validate", "failed", str(exc))
            _set_task(scene, "FAILED", "", _friendly_error(scene, exc, stage))
            self.report({"ERROR"}, str(exc))
            print(traceback.format_exc())
            return {"CANCELLED"}
        except Exception as exc:
            _append_status(scene, "failed", "error", str(exc))
            _set_task(scene, "FAILED", "", _friendly_error(scene, exc, stage))
            self.report({"ERROR"}, str(exc))
            print(traceback.format_exc())
            return {"CANCELLED"}


class JIMENG_OT_render_upload(bpy.types.Operator):
    bl_idname = "jimeng.render_upload"
    bl_label = "渲染"
    bl_description = variant.text("render_tooltip")

    def execute(self, context):
        scene = context.scene
        stage = "render"
        try:
            _clear_run_status(scene)
            state.clear_link(scene, reset_task=False)
            _set_task(scene, "RUNNING", "", "")

            _save_scene_config(scene)
            stage = "config"
            _append_status(scene, "config", "progress", "Fetching DCC protocol config")
            config = dcc_config.fetch_dcc_protocol_config(settings.DEFAULT_TARGET_URL)
            dcc_config.validate_export_protocol(config)
            update_dcc_protocol_properties(scene, config)
            sync_selected_camera_export_parameters(scene, sync_frame_range=False)
            if config.get("source") == "fallback":
                _append_status(scene, "config", "fallback", config.get("warning") or "Using default DCC protocol")
            else:
                _append_status(scene, "config", "success", "Loaded DCC protocol config")

            frame_start, frame_end = selected_frame_range(scene)
            dcc_config.validate_frame_range(config, frame_start, frame_end)
            stage = "render"
            _append_status(scene, "export", "progress", "Rendering frames {0}-{1}".format(frame_start, frame_end))
            video_path = viewport_render.render_preview_movie(scene, config)
            scene.jimeng_video_path = video_path
            stage = "validate"
            dcc_config.validate_file_size(video_path, config)
            _append_status(
                scene,
                "export",
                "success",
                "Created {0} ({1})".format(video_path, dcc_config.format_bytes(os.path.getsize(video_path))),
            )
            state.clear_link(scene, reset_task=False)
            stage = "bridge"
            _append_status(scene, "bridge", "progress", "Starting local bridge")
            result = upload_bridge.start_local_bridge(
                video_path,
                dcc_config.prompt_for_export(config, ""),
                settings.DEFAULT_TARGET_URL,
                max_file_size=dcc_config.video_protocol(config).get("file_size"),
            )
            scene.jimeng_redirect_url = result.get("redirect_url") or ""
            scene.jimeng_redirect_url_display = scene.jimeng_redirect_url
            scene.jimeng_link_ready = bool(scene.jimeng_redirect_url)
            _store_camera_cache(scene)
            _append_status(scene, "bridge", "success", "Dreamina link is ready")
            state.mark_link_success(scene)
            self.report({"INFO"}, "Dreamina link is ready.")
            return {"FINISHED"}
        except dcc_config.DccConfigError as exc:
            _append_status(scene, "validate", "failed", str(exc))
            _set_task(scene, "FAILED", "", _friendly_error(scene, exc, stage))
            self.report({"ERROR"}, str(exc))
            print(traceback.format_exc())
            return {"CANCELLED"}
        except Exception as exc:
            _append_status(scene, "failed", "error", str(exc))
            _set_task(scene, "FAILED", "", _friendly_error(scene, exc, stage))
            self.report({"ERROR"}, str(exc))
            print(traceback.format_exc())
            return {"CANCELLED"}


class _JIMENG_OT_open_redirect_url:
    def execute(self, context):
        scene = context.scene
        open_target = self.target
        if open_target not in upload_bridge.OPEN_TARGETS:
            scene.jimeng_status = "Unsupported Dreamina open target."
            self.report({"ERROR"}, scene.jimeng_status)
            return {"CANCELLED"}
        url = getattr(scene, "jimeng_redirect_url", "")
        if (
            (not url or not state.link_is_current(scene))
            and getattr(scene, "jimeng_uploader_mode", "VIEWPORT") == "EXISTING"
            and state.selected_existing_video_is_ready(scene)
        ):
            upload_result = bpy.ops.jimeng.upload_existing()
            if "FINISHED" not in upload_result:
                return {"CANCELLED"}
            url = getattr(scene, "jimeng_redirect_url", "")
        if not url or not state.link_is_current(scene):
            scene.jimeng_status = "No Jimeng link is ready yet."
            self.report({"ERROR"}, scene.jimeng_status)
            return {"CANCELLED"}

        try:
            config = dcc_config.fallback_config()
            result = upload_bridge.ensure_local_bridge(
                url,
                video_path=bpy.path.abspath(getattr(scene, "jimeng_video_path", "") or ""),
                prompt=dcc_config.prompt_for_export(config, getattr(scene, "jimeng_prompt", "")),
                target_url=settings.DEFAULT_TARGET_URL,
                max_file_size=dcc_config.video_protocol(config).get("file_size"),
            )
            url = result.get("redirect_url") or ""
            if not url:
                raise upload_bridge.UploadError("The refreshed Dreamina link is empty.")
            if result.get("restarted"):
                scene.jimeng_redirect_url = url
                scene.jimeng_redirect_url_display = url
                scene.jimeng_link_ready = True
                state.mark_link_success(scene)
                if getattr(scene, "jimeng_uploader_mode", "VIEWPORT") != "EXISTING":
                    _store_camera_cache(scene)
                _append_status(scene, "bridge", "success", "Expired local bridge restarted")
            transport_id = upload_bridge.create_transport_id()
            open_url = upload_bridge.redirect_url_for_open_target(url, open_target, transport_id)
        except Exception as exc:
            scene.jimeng_status = _friendly_error(scene, exc, "bridge")
            self.report({"ERROR"}, scene.jimeng_status)
            return {"CANCELLED"}

        if not webbrowser.open(open_url, new=2):
            scene.jimeng_status = variant.text("error_open_browser")
            self.report({"ERROR"}, scene.jimeng_status)
            return {"CANCELLED"}
        self.report({"INFO"}, variant.text("opened_import"))
        return {"FINISHED"}


class JIMENG_OT_open_generate(_JIMENG_OT_open_redirect_url, bpy.types.Operator):
    bl_idname = "jimeng.open_generate"
    bl_label = variant.text("open_generate")
    bl_description = ""
    target = upload_bridge.OPEN_TARGET_GENERATE


class JIMENG_OT_open_canvas(_JIMENG_OT_open_redirect_url, bpy.types.Operator):
    bl_idname = "jimeng.open_canvas"
    bl_label = variant.text("open_canvas")
    bl_description = ""
    target = upload_bridge.OPEN_TARGET_CANVAS

    def execute(self, context):
        scene = context.scene
        if getattr(scene, "jimeng_cli_canvas_enabled", False):
            if getattr(bpy.app, "background", False) or getattr(context, "window", None) is None:
                return bpy.ops.jimeng.upload_cli_canvas("EXEC_DEFAULT", segment_index=0)
            return bpy.ops.jimeng.upload_cli_canvas("INVOKE_DEFAULT", segment_index=0)
        return super().execute(context)


class JIMENG_OT_refresh_cli_canvases(bpy.types.Operator):
    bl_idname = "jimeng.refresh_cli_canvases"
    bl_label = "刷新云端画布"
    bl_description = "通过 dreamina-canvas CLI 拉取当前账号的云端画布列表"

    def execute(self, context):
        scene = context.scene
        try:
            items = canvas_cli.list_canvases(limit=50)
        except Exception as exc:
            msg = str(exc)
            scene.jimeng_cli_canvas_status = msg
            scene.jimeng_status = msg
            self.report({"ERROR"}, msg)
            return {"CANCELLED"}

        set_cached_cli_canvases(items)
        current_target = str(getattr(scene, "jimeng_cli_canvas_target", "") or "").strip()
        if not current_target and items:
            first_pid = items[0]["project_id"]
            scene.jimeng_cli_canvas_target = first_pid
            try:
                scene.jimeng_cli_canvas_select = first_pid
            except Exception:
                pass
            canvas_cli.save_cli_preferences(target=first_pid, cache=items)
        else:
            canvas_cli.save_cli_preferences(cache=items)
            try:
                pid = canvas_cli.extract_project_id(current_target) if current_target else ""
                cached_ids = {str(it.get("project_id") or "").lower() for it in items}
                scene.jimeng_cli_canvas_select = pid if (pid and pid.lower() in cached_ids) else "__MANUAL__"
            except Exception:
                pass

        msg = "已加载 {0} 个云端画布".format(len(items)) if items else "当前账号暂无画布，可手动粘贴画布 ID/链接"
        scene.jimeng_cli_canvas_status = msg
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class JIMENG_OT_open_cli_canvas_web(bpy.types.Operator):
    bl_idname = "jimeng.open_cli_canvas_web"
    bl_label = "在浏览器打开该画布"
    bl_description = "在默认浏览器中打开当前选中的目标画布网页"

    def execute(self, context):
        scene = context.scene
        try:
            url = canvas_cli.canvas_web_url(getattr(scene, "jimeng_cli_canvas_target", ""))
        except Exception as exc:
            scene.jimeng_cli_canvas_status = str(exc)
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        if not webbrowser.open(url, new=2):
            self.report({"ERROR"}, variant.text("error_open_browser"))
            return {"CANCELLED"}
        return {"FINISHED"}


class JIMENG_OT_upload_cli_canvas(bpy.types.Operator):
    bl_idname = "jimeng.upload_cli_canvas"
    bl_label = "直传至指定画布"
    bl_description = "通过 dreamina-canvas CLI 将视频直接上传至指定云端画布（本地即梦 AI 客户端打开该画布即可同步）"

    segment_index: bpy.props.IntProperty(default=0, min=0)

    _timer = None
    _thread = None
    _state = None

    def _resolve_upload_job(self, scene):
        target_raw = str(getattr(scene, "jimeng_cli_canvas_target", "") or "").strip()
        project_id = canvas_cli.extract_project_id(target_raw)

        if int(self.segment_index or 0) > 0:
            video_path = _resolve_ready_segment_path(scene, int(self.segment_index))
            title = os.path.splitext(os.path.basename(video_path))[0]
        else:
            mode = getattr(scene, "jimeng_uploader_mode", "VIEWPORT")
            video_path = bpy.path.abspath(getattr(scene, "jimeng_video_path", "") or "")
            if mode == "EXISTING":
                if not state.selected_existing_video_is_ready(scene):
                    raise canvas_cli.CanvasCliError("请先选择一个有效的本地视频文件。")
            else:
                if not (video_path and os.path.isfile(video_path) and state.link_is_current(scene)):
                    raise canvas_cli.CanvasCliError("请先渲染视频后再上传至指定画布。")
            title = os.path.splitext(os.path.basename(video_path))[0]

        config = dcc_config.fallback_config()
        max_size = dcc_config.video_protocol(config).get("file_size")
        return {
            "video_path": video_path,
            "project_id": project_id,
            "canvas_name": cli_canvas_display_name(project_id),
            "title": title,
            "max_file_size": max_size,
        }

    def _finish_upload(self, context, result, error_text, prev_task_state=None):
        scene = context.scene
        if error_text:
            scene.jimeng_cli_canvas_status = "上传失败：{0}".format(error_text)
            scene.jimeng_status = scene.jimeng_cli_canvas_status
            if int(self.segment_index or 0) == 0:
                if getattr(scene, "jimeng_redirect_url", "") and getattr(scene, "jimeng_link_ready", False):
                    _set_task(scene, "SUCCESS", "", "")
                elif prev_task_state and prev_task_state != "RUNNING":
                    _set_task(scene, prev_task_state, "", "")
                else:
                    _set_task(scene, "IDLE", "", "")
            self.report({"ERROR"}, error_text)
            return {"CANCELLED"}

        canvas_name = cli_canvas_display_name(result.get("project_id", ""))
        node_id = result.get("node_id") or ""
        seg_prefix = "第 {0} 段".format(self.segment_index) if int(self.segment_index or 0) > 0 else "视频"
        node_suffix = "（节点 {0}）".format(node_id) if node_id else ""
        msg = "{0}已直传至画布「{1}」{2}，本地即梦客户端打开即可同步".format(seg_prefix, canvas_name, node_suffix)
        scene.jimeng_cli_canvas_status = msg
        scene.jimeng_status = msg
        if int(self.segment_index or 0) == 0:
            if getattr(scene, "jimeng_redirect_url", "") and getattr(scene, "jimeng_link_ready", False):
                state.mark_link_success(scene)
            else:
                _set_task(scene, "SUCCESS", msg, "")
        self.report({"INFO"}, msg)
        return {"FINISHED"}

    def execute(self, context):
        scene = context.scene
        prev_task_state = getattr(scene, "jimeng_task_state", "IDLE")
        try:
            job = self._resolve_upload_job(scene)
        except Exception as exc:
            return self._finish_upload(context, None, str(exc), prev_task_state=prev_task_state)

        scene.jimeng_cli_canvas_status = "正在上传至画布「{0}」...".format(job["canvas_name"])
        try:
            result = canvas_cli.upload_video_to_canvas(
                job["video_path"],
                job["project_id"],
                title=job["title"],
                max_file_size=job["max_file_size"],
            )
            return self._finish_upload(context, result, "", prev_task_state=prev_task_state)
        except Exception as exc:
            return self._finish_upload(context, None, str(exc), prev_task_state=prev_task_state)

    def invoke(self, context, _event):
        if getattr(bpy.app, "background", False) or getattr(context, "window", None) is None:
            return self.execute(context)

        scene = context.scene
        prev_task_state = getattr(scene, "jimeng_task_state", "IDLE")
        try:
            job = self._resolve_upload_job(scene)
        except Exception as exc:
            return self._finish_upload(context, None, str(exc), prev_task_state=prev_task_state)

        self._state = {
            "done": False,
            "result": None,
            "error": "",
            "prev_task_state": prev_task_state,
            "status": "正在上传至画布「{0}」...".format(job["canvas_name"]),
        }
        scene.jimeng_cli_canvas_status = self._state["status"]
        scene.jimeng_status = self._state["status"]
        _set_task(scene, "RUNNING", self._state["status"], "")

        def _worker():
            try:
                def _on_status(text):
                    self._state["status"] = "「{0}」{1}".format(job["canvas_name"], text)

                res = canvas_cli.upload_video_to_canvas(
                    job["video_path"],
                    job["project_id"],
                    title=job["title"],
                    max_file_size=job["max_file_size"],
                    status_callback=_on_status,
                )
                self._state["result"] = res
            except Exception as exc:
                self._state["error"] = str(exc)
            finally:
                self._state["done"] = True

        self._thread = threading.Thread(target=_worker, daemon=True)
        self._thread.start()
        wm = context.window_manager
        self._timer = wm.event_timer_add(0.15, window=context.window)
        wm.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if event.type != "TIMER":
            return {"PASS_THROUGH"}
        scene = context.scene
        st = self._state or {}
        if st.get("status"):
            scene.jimeng_cli_canvas_status = st["status"]
            scene.jimeng_status = st["status"]
        for area in getattr(context.screen, "areas", ()) or ():
            if area.type == "VIEW_3D":
                area.tag_redraw()
        if not st.get("done"):
            return {"PASS_THROUGH"}
        if self._timer is not None:
            try:
                context.window_manager.event_timer_remove(self._timer)
            except Exception:
                pass
            self._timer = None
        return self._finish_upload(
            context,
            st.get("result"),
            st.get("error") or "",
            prev_task_state=st.get("prev_task_state"),
        )


class JIMENG_OT_preview_video(bpy.types.Operator):
    bl_idname = "jimeng.preview_video"
    bl_label = "预览"
    bl_description = variant.text("preview_tooltip")

    def execute(self, context):
        scene = context.scene
        video_path = bpy.path.abspath(getattr(scene, "jimeng_video_path", "") or "")
        if not video_path or not os.path.exists(video_path):
            scene.jimeng_status = "No preview video is ready yet."
            self.report({"ERROR"}, scene.jimeng_status)
            return {"CANCELLED"}

        bpy.ops.wm.path_open(filepath=video_path)
        self.report({"INFO"}, "Opened preview video.")
        return {"FINISHED"}


class JIMENG_OT_copy_redirect_url(bpy.types.Operator):
    bl_idname = "jimeng.copy_redirect_url"
    bl_label = "复制链接"
    bl_description = variant.text("copy_link_tooltip")

    def execute(self, context):
        scene = context.scene
        url = getattr(scene, "jimeng_redirect_url", "")
        if not url or not state.link_is_current(scene):
            scene.jimeng_status = "No Jimeng link is ready yet."
            self.report({"ERROR"}, scene.jimeng_status)
            return {"CANCELLED"}

        context.window_manager.clipboard = url
        self.report({"INFO"}, "Jimeng link copied.")
        return {"FINISHED"}


class JIMENG_OT_use_scene_split_range(bpy.types.Operator):
    bl_idname = "jimeng.use_scene_split_range"
    bl_label = "Use Scene Split Range"
    bl_description = "同步场景或选中相机的完整总帧范围（不截断）"

    def execute(self, context):
        scene = context.scene
        start, end = selected_camera_frame_range(scene)
        _set_split_range_from_source(scene, int(start), int(end))
        scene.jimeng_split_range_manual = False
        start, end = clamp_split_range(scene)
        scene.jimeng_status = "Split frame range synced: {0}-{1}".format(start, end)
        return {"FINISHED"}


class _JIMENG_SplitRenderMixin:
    def _prepare_split_context(self, scene):
        _clear_run_status(scene)
        _set_task(scene, "RUNNING", "", "")
        _save_scene_config(scene)
        _append_status(scene, "config", "progress", "Fetching DCC protocol config")
        config = dcc_config.fetch_dcc_protocol_config(settings.DEFAULT_TARGET_URL)
        dcc_config.validate_export_protocol(config)
        update_dcc_protocol_properties(scene, config)
        sync_selected_camera_export_parameters(scene, sync_frame_range=False)
        if config.get("source") == "fallback":
            _append_status(scene, "config", "fallback", config.get("warning") or "Using default DCC protocol")
        else:
            _append_status(scene, "config", "success", "Loaded DCC protocol config")
        segments = current_split_segments(scene)
        for _idx, seg_s, seg_e in segments:
            dcc_config.validate_frame_range(config, seg_s, seg_e)
        return config, segments


class JIMENG_OT_render_split_all(_JIMENG_SplitRenderMixin, bpy.types.Operator):
    bl_idname = "jimeng.render_split_all"
    bl_label = "拆段渲染全部"
    bl_description = "按每段帧数依次渲染所有分段为独立的 MP4 文件"

    def execute(self, context):
        scene = context.scene
        stage = "config"
        try:
            config, segments = self._prepare_split_context(scene)
            ensure_default_camera(scene)
            camera = scene.jimeng_camera
            if not camera or camera.type != "CAMERA":
                raise viewport_render.ViewportRenderError("Choose a valid Blender camera before exporting to Dreamina.")
            preview_mode = viewport_render.preview_mode_for_scene(scene)
            batch_dir = viewport_render.split_batch_output_dir(scene, camera, preview_mode)
            sig = split_input_signature(scene)
            payload = {"signature": sig, "batch_dir": batch_dir, "segments": {}}

            stage = "render"
            for idx, seg_s, seg_e in segments:
                _append_status(
                    scene,
                    "export",
                    "progress",
                    "Rendering part {0}/{1} ({2}-{3})".format(idx, len(segments), seg_s, seg_e),
                )
                seg_out = viewport_render.split_segment_output_path(
                    batch_dir, camera, preview_mode, idx, seg_s, seg_e
                )
                video_path = viewport_render.render_preview_movie(
                    scene, config, frame_range=(seg_s, seg_e), output_path=seg_out
                )
                stage = "validate"
                dcc_config.validate_file_size(video_path, config)
                size_bytes = os.path.getsize(video_path)
                payload["segments"][str(idx)] = {
                    "start": int(seg_s),
                    "end": int(seg_e),
                    "video_path": video_path,
                    "size_bytes": int(size_bytes),
                }
                save_split_results(scene, payload)
                if idx == 1:
                    scene.jimeng_video_path = video_path
                stage = "render"

            _set_task(scene, "SUCCESS", "", "")
            _append_status(scene, "export", "success", "Rendered all {0} segments".format(len(segments)))
            self.report({"INFO"}, "拆段渲染完成，共生成 {0} 个视频分段。".format(len(segments)))
            return {"FINISHED"}
        except dcc_config.DccConfigError as exc:
            _append_status(scene, "validate", "failed", str(exc))
            _set_task(scene, "FAILED", "", _friendly_error(scene, exc, stage))
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        except Exception as exc:
            _append_status(scene, "failed", "error", str(exc))
            _set_task(scene, "FAILED", "", _friendly_error(scene, exc, stage))
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class JIMENG_OT_render_split_segment(_JIMENG_SplitRenderMixin, bpy.types.Operator):
    bl_idname = "jimeng.render_split_segment"
    bl_label = "重渲此段"
    bl_description = "仅渲染或重新渲染指定分段"

    segment_index: bpy.props.IntProperty(default=1, min=1)

    def execute(self, context):
        scene = context.scene
        stage = "config"
        try:
            config, segments = self._prepare_split_context(scene)
            target_seg = next((item for item in segments if item[0] == int(self.segment_index)), None)
            if target_seg is None:
                raise ValueError("Invalid segment index: {0}".format(self.segment_index))
            idx, seg_s, seg_e = target_seg
            ensure_default_camera(scene)
            camera = scene.jimeng_camera
            if not camera or camera.type != "CAMERA":
                raise viewport_render.ViewportRenderError("Choose a valid Blender camera before exporting to Dreamina.")
            preview_mode = viewport_render.preview_mode_for_scene(scene)

            existing = load_split_results(scene)
            batch_dir = existing.get("batch_dir", "") if isinstance(existing, dict) else ""
            if not batch_dir or not os.path.isdir(batch_dir):
                batch_dir = viewport_render.split_batch_output_dir(scene, camera, preview_mode)
            seg_map = dict(existing.get("segments", {})) if isinstance(existing, dict) else {}

            stage = "render"
            _append_status(scene, "export", "progress", "Rendering part {0} ({1}-{2})".format(idx, seg_s, seg_e))
            seg_out = viewport_render.split_segment_output_path(
                batch_dir, camera, preview_mode, idx, seg_s, seg_e
            )
            video_path = viewport_render.render_preview_movie(
                scene, config, frame_range=(seg_s, seg_e), output_path=seg_out
            )
            stage = "validate"
            dcc_config.validate_file_size(video_path, config)
            seg_map[str(idx)] = {
                "start": int(seg_s),
                "end": int(seg_e),
                "video_path": video_path,
                "size_bytes": int(os.path.getsize(video_path)),
            }
            save_split_results(
                scene,
                {"signature": split_input_signature(scene), "batch_dir": batch_dir, "segments": seg_map},
            )
            _set_task(scene, "SUCCESS", "", "")
            _append_status(scene, "export", "success", "Rendered part {0}".format(idx))
            self.report({"INFO"}, "第 {0} 段渲染完成。".format(idx))
            return {"FINISHED"}
        except dcc_config.DccConfigError as exc:
            _append_status(scene, "validate", "failed", str(exc))
            _set_task(scene, "FAILED", "", _friendly_error(scene, exc, stage))
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        except Exception as exc:
            _append_status(scene, "failed", "error", str(exc))
            _set_task(scene, "FAILED", "", _friendly_error(scene, exc, stage))
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


def _resolve_ready_segment_path(scene, segment_index):
    results = load_split_results(scene)
    seg_map = results.get("segments", {}) if isinstance(results, dict) else {}
    info = seg_map.get(str(int(segment_index)), {}) if isinstance(seg_map, dict) else {}
    video_path = bpy.path.abspath(info.get("video_path", "") or "")
    if not video_path or not os.path.isfile(video_path):
        raise ValueError("第 {0} 段视频尚未生成或文件不存在。".format(segment_index))
    return video_path


class JIMENG_OT_preview_split_segment(bpy.types.Operator):
    bl_idname = "jimeng.preview_split_segment"
    bl_label = "预览分段"
    bl_description = "打开并预览该分段视频"

    segment_index: bpy.props.IntProperty(default=1, min=1)

    def execute(self, context):
        scene = context.scene
        try:
            video_path = _resolve_ready_segment_path(scene, self.segment_index)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        bpy.ops.wm.path_open(filepath=video_path)
        self.report({"INFO"}, "已打开第 {0} 段预览视频。".format(self.segment_index))
        return {"FINISHED"}


class JIMENG_OT_upload_split_segment(bpy.types.Operator):
    bl_idname = "jimeng.upload_split_segment"
    bl_label = "上传分段至即梦"
    bl_description = "将该分段视频导入到即梦生成页或画布"

    segment_index: bpy.props.IntProperty(default=1, min=1)
    target: bpy.props.StringProperty(default=upload_bridge.OPEN_TARGET_GENERATE)

    def execute(self, context):
        scene = context.scene
        open_target = str(self.target or upload_bridge.OPEN_TARGET_GENERATE)
        if open_target == upload_bridge.OPEN_TARGET_CANVAS and getattr(scene, "jimeng_cli_canvas_enabled", False):
            if getattr(bpy.app, "background", False) or getattr(context, "window", None) is None:
                return bpy.ops.jimeng.upload_cli_canvas("EXEC_DEFAULT", segment_index=int(self.segment_index))
            return bpy.ops.jimeng.upload_cli_canvas("INVOKE_DEFAULT", segment_index=int(self.segment_index))
        try:
            if open_target not in upload_bridge.OPEN_TARGETS:
                raise ValueError("Unsupported target: {0}".format(open_target))
            video_path = _resolve_ready_segment_path(scene, self.segment_index)
            config = dcc_config.fallback_config()
            max_size = dcc_config.video_protocol(config).get("file_size")
            result = upload_bridge.start_local_bridge(
                video_path,
                dcc_config.prompt_for_export(config, getattr(scene, "jimeng_prompt", "")),
                settings.DEFAULT_TARGET_URL,
                max_file_size=max_size,
            )
            redirect_url = result.get("redirect_url") or ""
            if not redirect_url:
                raise upload_bridge.UploadError("Failed to start local bridge for segment.")
            transport_id = upload_bridge.create_transport_id()
            open_url = upload_bridge.redirect_url_for_open_target(redirect_url, open_target, transport_id)
        except Exception as exc:
            msg = _friendly_error(scene, exc, "bridge")
            scene.jimeng_status = msg
            self.report({"ERROR"}, msg)
            return {"CANCELLED"}

        if not webbrowser.open(open_url, new=2):
            scene.jimeng_status = variant.text("error_open_browser")
            self.report({"ERROR"}, scene.jimeng_status)
            return {"CANCELLED"}
        self.report({"INFO"}, "已打开第 {0} 段上传页。".format(self.segment_index))
        return {"FINISHED"}


class JIMENG_OT_open_split_output_dir(bpy.types.Operator):
    bl_idname = "jimeng.open_split_output_dir"
    bl_label = "打开分段输出目录"
    bl_description = "打开当前拆段渲染的视频文件夹"

    def execute(self, context):
        scene = context.scene
        results = load_split_results(scene)
        batch_dir = results.get("batch_dir", "") if isinstance(results, dict) else ""
        if not batch_dir or not os.path.isdir(batch_dir):
            self.report({"ERROR"}, "尚无拆段渲染输出目录。")
            return {"CANCELLED"}
        bpy.ops.wm.path_open(filepath=batch_dir)
        return {"FINISHED"}


def _iter_action_fcurves(action):
    if action is None:
        return []
    fcurves = []
    for layer in getattr(action, "layers", ()):
        for strip in getattr(layer, "strips", ()):
            for bag in getattr(strip, "channelbags", ()):
                fcurves.extend(getattr(bag, "fcurves", ()))
    if not fcurves and hasattr(action, "fcurves"):
        fcurves.extend(action.fcurves)
    return fcurves


def _camera_angular_speeds(scene, camera, start_frame, end_frame):
    start = int(start_frame)
    end = int(end_frame)
    action = getattr(getattr(camera, "animation_data", None), "action", None)
    fcurves = _iter_action_fcurves(action)
    quat_fc = {fc.array_index: fc for fc in fcurves if fc.data_path == "rotation_quaternion"}
    euler_fc = {fc.array_index: fc for fc in fcurves if fc.data_path == "rotation_euler"}
    quats = []

    if len(quat_fc) == 4:
        for fr in range(start, end + 1):
            q = Quaternion((
                quat_fc[0].evaluate(fr),
                quat_fc[1].evaluate(fr),
                quat_fc[2].evaluate(fr),
                quat_fc[3].evaluate(fr),
            )).normalized()
            quats.append(q)
    elif len(euler_fc) == 3:
        mode = getattr(camera, "rotation_mode", "XYZ")
        if mode == "QUATERNION":
            mode = "XYZ"
        for fr in range(start, end + 1):
            e = Euler((
                euler_fc[0].evaluate(fr),
                euler_fc[1].evaluate(fr),
                euler_fc[2].evaluate(fr),
            ), mode)
            quats.append(e.to_quaternion().normalized())
    else:
        orig_fr = scene.frame_current
        try:
            for fr in range(start, end + 1):
                scene.frame_set(fr)
                quats.append(camera.matrix_world.to_quaternion().normalized())
        finally:
            scene.frame_set(orig_fr)

    n = len(quats)
    raw = [0.0] * n
    for i in range(n - 1):
        ang = math.degrees(quats[i].rotation_difference(quats[i + 1]).angle)
        raw[i] = ang
    if n >= 2:
        raw[-1] = raw[-2]
    smooth = []
    for i in range(n):
        lo = max(0, i - 2)
        hi = min(n, i + 3)
        smooth.append(sum(raw[lo:hi]) / float(hi - lo))
    return smooth


def _solve_whip_cuts_dp(scores, start_frame, total_len, k, min_c, max_c):
    min_0, min_m, min_l = min_c
    max_0, max_m, max_l = max_c
    neg_inf = -1.0
    dp_prev = {}
    parents = []
    for c0 in range(min_0 - 1, min(total_len - 1, max_0)):
        s = scores[c0]
        dp_prev[c0] = (s, s)

    for seg_idx in range(1, k - 1):
        dp_cur = {}
        parent_cur = {}
        for c in range(0, total_len - min_l):
            lo_prev = c - max_m
            hi_prev = c - min_m
            if hi_prev < 0:
                continue
            best = None
            best_p = -1
            for prev in range(max(0, lo_prev), hi_prev + 1):
                val = dp_prev.get(prev)
                if val is None:
                    continue
                cand = (min(val[0], scores[c]), val[1] + scores[c])
                if best is None or cand > best:
                    best = cand
                    best_p = prev
            if best is not None:
                dp_cur[c] = best
                parent_cur[c] = best_p
        dp_prev = dp_cur
        parents.append(parent_cur)

    best_final = None
    best_last_c = -1
    for prev, val in dp_prev.items():
        last_len = (total_len - 1) - prev
        if min_l <= last_len <= max_l:
            if best_final is None or val > best_final:
                best_final = val
                best_last_c = prev

    if best_final is None:
        return None
    cuts_idx = [best_last_c]
    cur = best_last_c
    for parent_map in reversed(parents):
        cur = parent_map[cur]
        cuts_idx.append(cur)
    cuts_idx.reverse()
    return best_final, [int(start_frame) + idx for idx in cuts_idx]


def detect_whip_pan_cut_points(scene, camera, start_frame, end_frame, max_frames, min_frames, overlap_frames=0):
    start = int(start_frame)
    end = int(end_frame)
    total_len = end - start + 1
    max_f = max(1, int(max_frames))
    min_f = max(1, int(min_frames))
    if total_len <= max_f:
        return []

    ov = max(0, min(int(overlap_frames), max(0, max_f - 2)))
    pad_prev = ov // 2
    pad_next = ov - pad_prev
    max_0 = max(1, max_f - pad_prev)
    max_m = max(1, max_f - ov)
    max_l = max(1, max_f - pad_next)
    req_0 = max(1, min_f - pad_prev)
    req_m = max(1, min_f - ov)
    req_l = max(1, min_f - pad_next)

    k_min = 2
    while k_min < 20 and (max_0 + max(0, k_min - 2) * max_m + max_l) < total_len:
        k_min += 1

    scores = _camera_angular_speeds(scene, camera, start, end)
    pref_min = max(min_f, min(180, max_f // 3))

    def solve_for_k(k):
        pref_c = (min(max_0, max(req_0, pref_min)), min(max_m, max(req_m, pref_min)), min(max_l, max(req_l, pref_min)))
        res = _solve_whip_cuts_dp(scores, start, total_len, k, pref_c, (max_0, max_m, max_l))
        if res is not None:
            return res
        return _solve_whip_cuts_dp(scores, start, total_len, k, (req_0, req_m, req_l), (max_0, max_m, max_l))

    best = solve_for_k(k_min)
    extra = solve_for_k(k_min + 1)
    if best is None and extra is None:
        segs = compute_split_segments(start, end, max_f, max_f, min_f, overlap_frames=ov)
        return [s[2] - pad_prev for s in segs[:-1]]
    if best is None:
        return extra[1]
    if extra is not None and extra[0][0] > max(best[0][0] * 1.4, 0.35):
        return extra[1]
    return best[1]


class JIMENG_OT_detect_split_cut_points(bpy.types.Operator):
    bl_idname = "jimeng.detect_split_cut_points"
    bl_label = "自动识别甩镜切点"
    bl_description = "分析选中相机转速，优先在高速甩镜/动态模糊处推荐切点（每段严格不超过 720 帧）"

    def execute(self, context):
        scene = context.scene
        camera = ensure_default_camera(scene)
        if not camera or camera.type != "CAMERA":
            self.report({"ERROR"}, "请先选择有效相机。")
            return {"CANCELLED"}
        ensure_split_range_properties(scene)
        start, end = clamp_split_range(scene)
        max_f = protocol_frame_limit(scene)
        min_f = min_frame_limit(scene)
        if (end - start + 1) < min_f:
            self.report({"ERROR"}, "总帧数不足最小要求 {0} 帧。".format(min_f))
            return {"CANCELLED"}
        if int(getattr(scene, "jimeng_split_overlap_frames", 0) or 0) == 0 and (end - start + 1) > max_f:
            scene.jimeng_split_overlap_frames = 10
        ov = int(getattr(scene, "jimeng_split_overlap_frames", 0) or 0)
        cuts = detect_whip_pan_cut_points(scene, camera, start, end, max_f, min_f, overlap_frames=ov)
        scene.jimeng_split_mode = "CUSTOM"
        scene.jimeng_split_cut_points = ", ".join(str(c) for c in cuts)
        segs = current_split_segments(scene)
        scene.jimeng_status = "已识别 {0} 个甩镜切点（共 {1} 段，重叠 {2} 帧）".format(len(cuts), len(segs), ov)
        self.report({"INFO"}, scene.jimeng_status)
        return {"FINISHED"}


CLASSES = (
    JIMENG_OT_load_config,
    JIMENG_OT_use_scene_frame_range,
    JIMENG_OT_use_scene_split_range,
    JIMENG_OT_detect_split_cut_points,
    JIMENG_OT_set_uploader_mode,
    JIMENG_OT_toggle_default_params,
    JIMENG_OT_upload_existing,
    JIMENG_OT_render_upload,
    JIMENG_OT_render_split_all,
    JIMENG_OT_render_split_segment,
    JIMENG_OT_preview_split_segment,
    JIMENG_OT_upload_split_segment,
    JIMENG_OT_open_split_output_dir,
    JIMENG_OT_open_generate,
    JIMENG_OT_open_canvas,
    JIMENG_OT_refresh_cli_canvases,
    JIMENG_OT_open_cli_canvas_web,
    JIMENG_OT_upload_cli_canvas,
    JIMENG_OT_preview_video,
    JIMENG_OT_copy_redirect_url,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
