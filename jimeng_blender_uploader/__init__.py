"""Blender add-on for exporting preview videos to Jimeng/Dreamina."""

from __future__ import annotations

bl_info = {
    "name": '即梦 Seedance 2.5 预览渲染上传器',
    "author": "dreamina",
    "version": (2, 3, 0),
    "blender": (3, 6, 0),
    "location": "View3D > Sidebar > Jimeng",
    "description": "Render or choose a preview video and import it into Jimeng/Dreamina Web.",
    "category": "Import-Export",
}

import importlib
import json

import bpy
from bpy.app.handlers import persistent

from . import canvas_cli, dcc_config, operators, panel, settings, state, upload_bridge, variant, viewport_render

dcc_config = importlib.reload(dcc_config)
variant = importlib.reload(variant)
settings = importlib.reload(settings)
upload_bridge = importlib.reload(upload_bridge)
canvas_cli = importlib.reload(canvas_cli)
viewport_render = importlib.reload(viewport_render)
state = importlib.reload(state)
operators = importlib.reload(operators)
panel = importlib.reload(panel)

_FRAME_RANGE_UPDATING = False
_SPLIT_RANGE_UPDATING = False
_CLI_CANVAS_SYNCING = False
_CLI_CANVAS_ENUM_ITEMS = []
_EXPORT_SYNC_INTERVAL_SECONDS = 3.0
_DESTINATION_ACTION_GENERATE = 1
_DESTINATION_ACTION_CANVAS = 2
_DESTINATION_ACTIONS_ACTIVE = _DESTINATION_ACTION_GENERATE | _DESTINATION_ACTION_CANVAS
_PANEL_ACTION_SYNC_FRAME_RANGE = 1
_PANEL_ACTION_RENDER = 2
_PANEL_ACTION_PREVIEW = 4


def _initialize_scene(scene):
    if scene is None:
        return
    operators.initialize_scene_defaults(scene)


def _safe_initialize_scene(scene):
    try:
        _initialize_scene(scene)
    except Exception:
        pass


def _safe_update_dcc_protocol_properties(scene):
    if scene is None:
        return
    try:
        operators.update_dcc_protocol_properties(scene)
    except Exception:
        pass


@persistent
def _initialize_after_file_load(_dummy):
    scene = getattr(bpy.context, "scene", None)
    _safe_initialize_scene(scene)
    sync_cli_canvas_scene_defaults(scene)
    _safe_update_dcc_protocol_properties(scene)


def _camera_poll(_self, obj):
    return obj is not None and obj.type == "CAMERA"


def _camera_key(camera):
    if camera is None:
        return ""
    return getattr(camera, "name_full", None) or getattr(camera, "name", "")


def _camera_cache(scene):
    try:
        data = json.loads(getattr(scene, "jimeng_camera_cache_json", "") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_camera_cache(scene, cache):
    try:
        scene.jimeng_camera_cache_json = json.dumps(cache, ensure_ascii=False)
    except Exception:
        scene.jimeng_camera_cache_json = "{}"


def _invalidate_link(scene, _context=None):
    if getattr(scene, "jimeng_task_state", "IDLE") == "RUNNING":
        return
    state.clear_link(scene, reset_task=True)


def load_camera_cache(scene, camera):
    key = _camera_key(camera)
    scene.jimeng_active_camera_key = key
    if not key:
        scene.jimeng_prompt = ""
        scene.jimeng_redirect_url = ""
        scene.jimeng_redirect_url_display = ""
        scene.jimeng_link_ready = False
        state.clear_link(scene, reset_task=True)
        return

    cached = _camera_cache(scene).get(key)
    if isinstance(cached, dict):
        scene.jimeng_redirect_url = cached.get("redirect_url", "") or ""
        scene.jimeng_redirect_url_display = scene.jimeng_redirect_url
        scene.jimeng_link_ready = bool(scene.jimeng_redirect_url)
        state.clear_link(scene, reset_task=True)
        return

    scene.jimeng_redirect_url = ""
    scene.jimeng_redirect_url_display = ""
    scene.jimeng_link_ready = False
    state.clear_link(scene, reset_task=True)


def _camera_update(scene, _context):
    scene.jimeng_active_camera_key = _camera_key(getattr(scene, "jimeng_camera", None))
    try:
        scene.jimeng_frame_range_manual = False
        scene.jimeng_split_range_manual = False
        operators.sync_selected_camera_export_parameters(scene, sync_frame_range=True)
    except Exception:
        pass
    _invalidate_link(scene)


def _redirect_display_update(scene, _context):
    actual = getattr(scene, "jimeng_redirect_url", "")
    if getattr(scene, "jimeng_redirect_url_display", "") != actual:
        scene.jimeng_redirect_url_display = actual


def _destination_actions_get(scene):
    # Camera render actions become active after a successful render. Local-file
    # actions become active as soon as a supported video is selected.
    if state.destination_actions_ready(scene):
        return _DESTINATION_ACTIONS_ACTIVE
    return 0


def _destination_actions_set(_scene, value):
    # Both ready actions are selected. Clicking one temporarily clears its bit;
    # use the remaining value to dispatch the action that was clicked.
    value = int(value)
    if value == _DESTINATION_ACTION_CANVAS:
        bpy.ops.jimeng.open_generate()
    elif value == _DESTINATION_ACTION_GENERATE:
        bpy.ops.jimeng.open_canvas()


def _panel_actions_get(scene):
    if (
        getattr(scene, "jimeng_uploader_mode", "VIEWPORT") == "VIEWPORT"
        and getattr(scene, "jimeng_camera", None)
        and getattr(scene, "jimeng_task_state", "IDLE") != "RUNNING"
    ):
        try:
            if not operators.selected_ui_frame_range_too_short(scene):
                return _PANEL_ACTION_RENDER
        except Exception:
            pass
    return 0


def _panel_actions_set(scene, value):
    changed = int(value) ^ _panel_actions_get(scene)
    if changed & _PANEL_ACTION_SYNC_FRAME_RANGE:
        bpy.ops.jimeng.use_scene_frame_range()
    elif changed & _PANEL_ACTION_RENDER:
        bpy.ops.jimeng.render_upload()
    elif changed & _PANEL_ACTION_PREVIEW:
        bpy.ops.jimeng.preview_video()


def _frame_limit_display_get(scene):
    try:
        return operators.frame_limit_label(scene)
    except Exception:
        return str(dcc_config.DEFAULT_DURATION * dcc_config.DEFAULT_FPS)


def _frame_range_update(scene, _context):
    global _FRAME_RANGE_UPDATING
    if _FRAME_RANGE_UPDATING:
        return
    if not operators.frame_range_syncing():
        scene.jimeng_frame_range_manual = True
    try:
        _FRAME_RANGE_UPDATING = True
        operators.clamp_frame_range(scene)
    except Exception:
        pass
    finally:
        _FRAME_RANGE_UPDATING = False
    _invalidate_link(scene)


def _split_enabled_update(scene, _context):
    try:
        operators.ensure_split_range_properties(scene)
        operators.clamp_split_chunk_frames(scene)
    except Exception:
        pass


def _split_range_update(scene, _context):
    global _SPLIT_RANGE_UPDATING
    if _SPLIT_RANGE_UPDATING:
        return
    if not operators.frame_range_syncing():
        scene.jimeng_split_range_manual = True
    try:
        _SPLIT_RANGE_UPDATING = True
        operators.clamp_split_range(scene)
    except Exception:
        pass
    finally:
        _SPLIT_RANGE_UPDATING = False


def _split_chunk_update(scene, _context):
    global _SPLIT_RANGE_UPDATING
    if _SPLIT_RANGE_UPDATING:
        return
    try:
        _SPLIT_RANGE_UPDATING = True
        operators.clamp_split_chunk_frames(scene)
    except Exception:
        pass
    finally:
        _SPLIT_RANGE_UPDATING = False


def _cli_canvas_items(scene, _context):
    global _CLI_CANVAS_ENUM_ITEMS
    items = [("__MANUAL__", "手填画布 ID / 链接", "在下方输入框直接粘贴画布链接或 UUID")]
    cached = operators.get_cached_cli_canvases()
    for entry in cached:
        pid = str(entry.get("project_id") or "").strip()
        if not pid:
            continue
        name = str(entry.get("name") or pid[:8]).strip()
        web_url = str(entry.get("web_url") or "")
        items.append((pid, name, web_url))
    _CLI_CANVAS_ENUM_ITEMS = items
    return _CLI_CANVAS_ENUM_ITEMS


def _cli_canvas_enabled_update(scene, _context):
    if _CLI_CANVAS_SYNCING:
        return
    enabled = bool(getattr(scene, "jimeng_cli_canvas_enabled", False))
    canvas_cli.save_cli_preferences(enabled=enabled)
    if enabled and not operators.get_cached_cli_canvases():
        scene.jimeng_cli_canvas_status = "点击右侧刷新按钮加载云端画布，或直接粘贴画布链接/ID"


def _cli_canvas_select_update(scene, _context):
    global _CLI_CANVAS_SYNCING
    if _CLI_CANVAS_SYNCING:
        return
    selected = str(getattr(scene, "jimeng_cli_canvas_select", "") or "").strip()
    if selected and selected != "__MANUAL__":
        try:
            _CLI_CANVAS_SYNCING = True
            scene.jimeng_cli_canvas_target = selected
        finally:
            _CLI_CANVAS_SYNCING = False
        canvas_cli.save_cli_preferences(target=selected)


def _cli_canvas_target_update(scene, _context):
    global _CLI_CANVAS_SYNCING
    if _CLI_CANVAS_SYNCING:
        return
    raw = str(getattr(scene, "jimeng_cli_canvas_target", "") or "").strip()
    canvas_cli.save_cli_preferences(target=raw)
    try:
        pid = canvas_cli.extract_project_id(raw) if raw else ""
    except Exception:
        pid = ""
    cached_ids = {str(item.get("project_id") or "").lower() for item in operators.get_cached_cli_canvases()}
    desired_enum = pid if (pid and pid.lower() in cached_ids) else "__MANUAL__"
    if getattr(scene, "jimeng_cli_canvas_select", "__MANUAL__") != desired_enum:
        try:
            _CLI_CANVAS_SYNCING = True
            scene.jimeng_cli_canvas_select = desired_enum
        except Exception:
            pass
        finally:
            _CLI_CANVAS_SYNCING = False


def sync_cli_canvas_scene_defaults(scene):
    global _CLI_CANVAS_SYNCING
    if scene is None:
        return
    prefs = canvas_cli.load_cli_preferences()
    operators.set_cached_cli_canvases(prefs.get("cache") or [])
    try:
        _CLI_CANVAS_SYNCING = True
        scene.jimeng_cli_canvas_enabled = bool(prefs.get("enabled", False))
        target = str(prefs.get("target") or "").strip()
        scene.jimeng_cli_canvas_target = target
        try:
            pid = canvas_cli.extract_project_id(target) if target else ""
        except Exception:
            pid = ""
        cached_ids = {str(item.get("project_id") or "").lower() for item in operators.get_cached_cli_canvases()}
        scene.jimeng_cli_canvas_select = pid if (pid and pid.lower() in cached_ids) else "__MANUAL__"
    except Exception:
        pass
    finally:
        _CLI_CANVAS_SYNCING = False


def _sync_export_parameters_timer():
    scene = getattr(bpy.context, "scene", None)
    if not scene:
        return _EXPORT_SYNC_INTERVAL_SECONDS
    if not hasattr(scene, "jimeng_uploader_mode"):
        return _EXPORT_SYNC_INTERVAL_SECONDS
    if getattr(scene, "jimeng_uploader_mode", "VIEWPORT") != "VIEWPORT":
        return _EXPORT_SYNC_INTERVAL_SECONDS
    if getattr(scene, "jimeng_task_state", "IDLE") == "RUNNING":
        return _EXPORT_SYNC_INTERVAL_SECONDS

    try:
        before = state.input_signature(scene)
        operators.sync_selected_camera_export_parameters(scene)
        after = state.input_signature(scene)
        if before != after or (
            getattr(scene, "jimeng_link_signature", "") and not state.link_is_current(scene)
        ):
            _invalidate_link(scene)
    except Exception:
        pass
    return _EXPORT_SYNC_INTERVAL_SECONDS


def _register_timer(callback, first_interval, persistent=False):
    try:
        if bpy.app.timers.is_registered(callback):
            return
    except Exception:
        pass
    bpy.app.timers.register(
        callback,
        first_interval=first_interval,
        persistent=persistent,
    )


def _unregister_timer(callback):
    try:
        if bpy.app.timers.is_registered(callback):
            bpy.app.timers.unregister(callback)
    except Exception:
        pass


def register():
    bpy.types.Scene.jimeng_uploader_mode = bpy.props.EnumProperty(
        name="Mode",
        translation_context="JIMENG_DCC",
        items=(
            (
                "VIEWPORT",
                variant.text("mode_camera_display"),
                variant.text("mode_camera_tooltip"),
            ),
            (
                "EXISTING",
                variant.text("mode_local_display"),
                variant.text("mode_local_tooltip"),
            ),
        ),
        default="VIEWPORT",
        update=_invalidate_link,
    )
    bpy.types.Scene.jimeng_video_path = bpy.props.StringProperty(
        name="Video",
        subtype="FILE_PATH",
        description="Existing preview video to upload",
        default="",
        update=_invalidate_link,
    )
    bpy.types.Scene.jimeng_output_dir = bpy.props.StringProperty(
        name="Output Dir",
        subtype="DIR_PATH",
        description="Directory for generated preview videos",
        default="",
        update=_invalidate_link,
    )
    bpy.types.Scene.jimeng_camera = bpy.props.PointerProperty(
        name="Camera",
        type=bpy.types.Object,
        poll=_camera_poll,
        description="Camera used for viewport render",
        update=_camera_update,
    )
    bpy.types.Scene.jimeng_resolution = bpy.props.EnumProperty(
        name="Resolution",
        items=(
            ("360p", "360P", "Use Origin aspect ratio with a 360px short edge"),
            ("480p", "480P", "Use Origin aspect ratio with a 480px short edge"),
            ("720p", "720P", "Use Origin aspect ratio with a 720px short edge"),
            ("1080p", "1080P", "Use Origin aspect ratio with a 1080px short edge"),
            ("origin", "Origin", "Use the live Output resolution and percentage"),
        ),
        default=dcc_config.DEFAULT_RESOLUTION_KEY,
        options={"SKIP_SAVE"},
        update=_invalidate_link,
    )
    bpy.types.Scene.jimeng_frame_start = bpy.props.IntProperty(
        name="start",
        description="",
        default=1,
        min=-100000,
        max=100000,
        options={"SKIP_SAVE"},
        update=_frame_range_update,
    )
    bpy.types.Scene.jimeng_frame_end = bpy.props.IntProperty(
        name="end",
        description="",
        default=120,
        min=-100000,
        max=100000,
        options={"SKIP_SAVE"},
        update=_frame_range_update,
    )
    bpy.types.Scene.jimeng_frame_range_initialized = bpy.props.BoolProperty(
        name="Jimeng Frame Range Initialized",
        default=False,
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_frame_range_manual = bpy.props.BoolProperty(
        name="Jimeng Frame Range Manual",
        default=False,
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_split_enabled = bpy.props.BoolProperty(
        name="拆段渲染",
        description="将超过上限的帧范围拆分为多段（每段不超过最大帧数）依次渲染",
        default=False,
        options={"SKIP_SAVE"},
        update=_split_enabled_update,
    )
    bpy.types.Scene.jimeng_split_mode = bpy.props.EnumProperty(
        name="拆段方式",
        description="选择按固定帧数等长拆段，或按指定切分帧号拆段",
        items=(
            ("FIXED", "等长拆段", "按每段帧数自动等长切分并均衡尾段"),
            ("CUSTOM", "自定义切点", "按输入的切分帧号拆段（支持一键识别甩镜切点）"),
        ),
        default="FIXED",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_split_cut_points = bpy.props.StringProperty(
        name="切分帧",
        description="逗号分隔的切分帧号（如 477, 1135, 1400）",
        default="",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_split_overlap_frames = bpy.props.IntProperty(
        name="段间重叠",
        description="相邻两段重叠的总帧数（平分到前段末尾与后段开头），便于后期动态模糊或叠化拼接",
        default=0,
        min=0,
        max=60,
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_split_start = bpy.props.IntProperty(
        name="总起始帧",
        default=1,
        min=-100000,
        max=100000,
        options={"SKIP_SAVE"},
        update=_split_range_update,
    )
    bpy.types.Scene.jimeng_split_end = bpy.props.IntProperty(
        name="总结束帧",
        default=120,
        min=-100000,
        max=100000,
        options={"SKIP_SAVE"},
        update=_split_range_update,
    )
    bpy.types.Scene.jimeng_split_range_initialized = bpy.props.BoolProperty(
        name="Jimeng Split Range Initialized",
        default=False,
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_split_range_manual = bpy.props.BoolProperty(
        name="Jimeng Split Range Manual",
        default=False,
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_split_chunk_frames = bpy.props.IntProperty(
        name="每段帧数",
        description="每段最大帧数（不得超过即梦单视频帧数上限）",
        default=dcc_config.DEFAULT_DURATION * dcc_config.DEFAULT_FPS,
        min=1,
        max=100000,
        options={"SKIP_SAVE"},
        update=_split_chunk_update,
    )
    bpy.types.Scene.jimeng_split_results_json = bpy.props.StringProperty(
        name="Split Render Results",
        default="{}",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_include_audio = bpy.props.BoolProperty(
        name="导出音频",
        description="导出视频时自动混入序列编辑器（VSE）中对应帧范围的音频轨（AAC）",
        default=True,
        options={"SKIP_SAVE"},
        update=_invalidate_link,
    )
    bpy.types.Scene.jimeng_default_params_expanded = bpy.props.BoolProperty(
        name=variant.text("default_params_tooltip"),
        description="",
        translation_context="JIMENG_DCC",
        default=True,
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_prompt = bpy.props.StringProperty(
        name="Prompt",
        description="Prompt filled into Jimeng/Dreamina after upload",
        default="",
        maxlen=4096,
    )
    bpy.types.Scene.jimeng_redirect_url = bpy.props.StringProperty(
        name="Jimeng Link",
        default="",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_redirect_url_display = bpy.props.StringProperty(
        name="",
        description="",
        default="",
        options={"SKIP_SAVE"},
        update=_redirect_display_update,
    )
    bpy.types.Scene.jimeng_link_ready = bpy.props.BoolProperty(
        name="Jimeng Link Ready",
        default=False,
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_destination_actions = bpy.props.EnumProperty(
        name="",
        description="",
        translation_context="JIMENG_DCC",
        items=(
            (
                "GENERATE",
                variant.text("generate"),
                variant.text("open_generate"),
                "NONE",
                _DESTINATION_ACTION_GENERATE,
            ),
            (
                "CANVAS",
                variant.text("canvas"),
                variant.text("open_canvas"),
                "NONE",
                _DESTINATION_ACTION_CANVAS,
            ),
        ),
        options={"ENUM_FLAG", "SKIP_SAVE"},
        get=_destination_actions_get,
        set=_destination_actions_set,
    )
    bpy.types.Scene.jimeng_panel_actions = bpy.props.EnumProperty(
        name="",
        description="",
        translation_context="JIMENG_DCC",
        items=(
            (
                "SYNC_FRAME_RANGE",
                variant.text("sync_frame_range"),
                variant.text("scene_frame_range_tooltip"),
                "FILE_REFRESH",
                _PANEL_ACTION_SYNC_FRAME_RANGE,
            ),
            (
                "RENDER",
                variant.text("render"),
                variant.text("render_tooltip"),
                "NONE",
                _PANEL_ACTION_RENDER,
            ),
            (
                "PREVIEW",
                variant.text("preview"),
                variant.text("preview_tooltip"),
                "NONE",
                _PANEL_ACTION_PREVIEW,
            ),
        ),
        options={"ENUM_FLAG", "SKIP_SAVE"},
        get=_panel_actions_get,
        set=_panel_actions_set,
    )
    bpy.types.Scene.jimeng_canvas_url = bpy.props.StringProperty(
        name="Canvas URL",
        description="Canvas project link supplied by the user or an external integration",
        default="",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_upload_destination = bpy.props.EnumProperty(
        name="上传到",
        description="Choose where the rendered video is uploaded",
        items=(
            (
                "HOME",
                variant.text("destination_home"),
                "Upload to the Dreamina home page",
                "HOME",
                0,
            ),
            (
                "NEW_CANVAS",
                variant.text("destination_new_canvas"),
                "Create a new Canvas and upload the video",
                "ADD",
                1,
            ),
            (
                "TARGET_CANVAS",
                variant.text("destination_target_canvas"),
                "Upload the video to a Canvas link",
                "URL",
                2,
            ),
        ),
        default="HOME",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_link_signature = bpy.props.StringProperty(
        name="Jimeng Link Signature",
        default="",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_camera_cache_json = bpy.props.StringProperty(
        name="Jimeng Camera Cache",
        default="{}",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_active_camera_key = bpy.props.StringProperty(
        name="Jimeng Active Camera Key",
        default="",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_status = bpy.props.StringProperty(
        name="Status",
        default="Ready.",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_status_detail = bpy.props.StringProperty(
        name="Status Detail",
        default="",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_task_state = bpy.props.EnumProperty(
        name="Task State",
        items=(
            ("IDLE", "Idle", ""),
            ("RUNNING", "Running", ""),
            ("SUCCESS", "Success", ""),
            ("FAILED", "Failed", ""),
        ),
        default="IDLE",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_task_message = bpy.props.StringProperty(
        name="Task Message",
        default="",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_error_message = bpy.props.StringProperty(
        name="Error Message",
        default="",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_dcc_fps = bpy.props.IntProperty(
        name="DCC FPS",
        default=dcc_config.DEFAULT_FPS,
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_dcc_container_format = bpy.props.StringProperty(
        name="DCC Container",
        default=dcc_config.DEFAULT_CONTAINER_FORMAT,
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_dcc_codec = bpy.props.StringProperty(
        name="DCC Codec",
        default=dcc_config.DEFAULT_CODEC,
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_dcc_file_size_label = bpy.props.StringProperty(
        name="DCC File Size",
        default="200M",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_dcc_min_frame_num = bpy.props.IntProperty(
        name="DCC Min Frame Count",
        default=dcc_config.DEFAULT_MIN_FRAME_NUM,
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_dcc_max_frame_num = bpy.props.IntProperty(
        name="DCC Max Frame Count",
        default=dcc_config.DEFAULT_DURATION * dcc_config.DEFAULT_FPS,
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_cli_canvas_enabled = bpy.props.BoolProperty(
        name="指定画布直传",
        description="开启后，点击「画布」将通过 dreamina-canvas CLI 直接上传至下方指定云端画布，本地即梦 AI 客户端打开该画布即可同步（无需浏览器）",
        default=False,
        options={"SKIP_SAVE"},
        update=_cli_canvas_enabled_update,
    )
    bpy.types.Scene.jimeng_cli_canvas_select = bpy.props.EnumProperty(
        name="目标画布",
        description="从云端画布列表中选择目标画布",
        items=_cli_canvas_items,
        options={"SKIP_SAVE"},
        update=_cli_canvas_select_update,
    )
    bpy.types.Scene.jimeng_cli_canvas_target = bpy.props.StringProperty(
        name="画布 ID/链接",
        description="粘贴即梦画布链接（https://jimeng.jianying.com/ai-tool/ai-canvas/...）或画布 UUID",
        default="",
        options={"SKIP_SAVE"},
        update=_cli_canvas_target_update,
    )
    bpy.types.Scene.jimeng_cli_canvas_status = bpy.props.StringProperty(
        name="CLI 画布状态",
        default="",
        options={"SKIP_SAVE"},
    )
    bpy.types.Scene.jimeng_frame_limit_display = bpy.props.StringProperty(
        name="Frame Limit",
        get=_frame_limit_display_get,
        options={"SKIP_SAVE"},
    )
    operators.register()
    panel.register()
    if _initialize_after_file_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_initialize_after_file_load)
    scene = getattr(bpy.context, "scene", None)
    _safe_initialize_scene(scene)
    sync_cli_canvas_scene_defaults(scene)
    _safe_update_dcc_protocol_properties(scene)
    _register_timer(
        _sync_export_parameters_timer,
        first_interval=_EXPORT_SYNC_INTERVAL_SECONDS,
        persistent=True,
    )


def unregister():
    _unregister_timer(_sync_export_parameters_timer)
    if _initialize_after_file_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_initialize_after_file_load)
    panel.unregister()
    operators.unregister()

    for name in (
        "jimeng_uploader_mode",
        "jimeng_video_path",
        "jimeng_output_dir",
        "jimeng_camera",
        "jimeng_resolution",
        "jimeng_frame_start",
        "jimeng_frame_end",
        "jimeng_frame_range_initialized",
        "jimeng_frame_range_manual",
        "jimeng_split_enabled",
        "jimeng_split_mode",
        "jimeng_split_cut_points",
        "jimeng_split_overlap_frames",
        "jimeng_split_start",
        "jimeng_split_end",
        "jimeng_split_range_initialized",
        "jimeng_split_range_manual",
        "jimeng_split_chunk_frames",
        "jimeng_split_results_json",
        "jimeng_include_audio",
        "jimeng_default_params_expanded",
        "jimeng_prompt",
        "jimeng_redirect_url",
        "jimeng_redirect_url_display",
        "jimeng_link_ready",
        "jimeng_destination_actions",
        "jimeng_panel_actions",
        "jimeng_canvas_url",
        "jimeng_upload_destination",
        "jimeng_link_signature",
        "jimeng_camera_cache_json",
        "jimeng_active_camera_key",
        "jimeng_status",
        "jimeng_status_detail",
        "jimeng_task_state",
        "jimeng_task_message",
        "jimeng_error_message",
        "jimeng_dcc_fps",
        "jimeng_dcc_container_format",
        "jimeng_dcc_codec",
        "jimeng_dcc_file_size_label",
        "jimeng_dcc_min_frame_num",
        "jimeng_dcc_max_frame_num",
        "jimeng_cli_canvas_enabled",
        "jimeng_cli_canvas_select",
        "jimeng_cli_canvas_target",
        "jimeng_cli_canvas_status",
        "jimeng_frame_limit_display",
    ):
        if hasattr(bpy.types.Scene, name):
            delattr(bpy.types.Scene, name)
