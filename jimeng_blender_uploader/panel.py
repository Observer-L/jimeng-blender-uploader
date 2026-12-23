"""Blender UI panel for Jimeng/Dreamina uploader."""

from __future__ import annotations

import os

import bpy

from . import dcc_config, operators, settings, state, upload_bridge, variant, viewport_render


def _label_factor(context):
    base_factor = 0.31
    region_width = int(getattr(getattr(context, "region", None), "width", 0) or 0)
    if region_width <= 0:
        return base_factor
    min_label_factor = 148.0 / float(region_width)
    return min(0.40, max(base_factor, min_label_factor))


PANEL_TITLE_INDENT = "    "
ACTION_INDENT_FACTOR = 0.0


def _label_lines(text):
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    return [" ".join(lines)] if lines else [""]


def _contains_cjk(text):
    return any("\u4e00" <= char <= "\u9fff" for char in str(text or ""))


def _wrap_label_lines(text, context=None, label_factor=None):
    lines = _label_lines(text)
    if len(lines) != 1:
        return lines

    label = lines[0]
    region_width = int(getattr(getattr(context, "region", None), "width", 0) or 0)
    if not label or not region_width or not label_factor:
        return lines

    label_width = float(region_width) * float(label_factor)
    if _contains_cjk(label) and len(label) > 4 and label_width < 170:
        return [label[:4], label[4:]]

    words = label.split()
    if len(words) > 1 and label_width < 170:
        return words

    return lines


def _draw_form_label(layout, text, context=None, label_factor=None):
    lines = _wrap_label_lines(text, context=context, label_factor=label_factor)
    if len(lines) == 1:
        label_row = layout.row(align=True)
        label_row.alignment = "RIGHT"
        label_row.label(text=lines[0], translate=False)
        return

    label_col = layout.column(align=True)
    for line in lines:
        line_row = label_col.row(align=True)
        line_row.alignment = "RIGHT"
        line_row.label(text=line, translate=False)


def _hint_row(box, label_factor, text):
    split = box.split(factor=label_factor, align=True)
    split.separator()
    hint = split.row(align=True)
    # Blender's native UILayout label has no per-widget font-size API. Keep these
    # hint rows as visually quiet as the stock UI allows; true smaller text would
    # require custom drawing outside the standard add-on panel widgets.
    hint.scale_y = 0.55
    hint.enabled = False
    hint.label(text=text, translate=False)


def _form_split(box, label_factor, text, context=None):
    split = box.split(factor=label_factor, align=True)
    _draw_form_label(split, text, context=context, label_factor=label_factor)
    return split


def _mode_row(box, scene, label_factor, context):
    split = _form_split(box, label_factor, variant.text("video_upload_method"), context=context)
    mode_row = split.row(align=True)
    mode_row.scale_y = 1.15
    mode_row.prop_enum(
        scene,
        "jimeng_uploader_mode",
        "VIEWPORT",
        text=variant.text("mode_camera_display"),
        translate=False,
    )
    mode_row.prop_enum(
        scene,
        "jimeng_uploader_mode",
        "EXISTING",
        text=variant.text("mode_local_display"),
        translate=False,
    )


def _action_row(box, label_factor=ACTION_INDENT_FACTOR):
    if label_factor <= 0:
        row = box.row(align=True)
        row.scale_y = 1.25
        return row
    split = box.split(factor=label_factor, align=True)
    split.separator()
    row = split.row(align=True)
    row.scale_y = 1.25
    return row


def _error_row(box, text):
    if not text:
        return
    row = box.row(align=True)
    row.scale_y = 0.75
    row.alert = True
    row.label(text=text, translate=False)


def _button_hint_row(box, text):
    if not text:
        return
    row = box.row(align=True)
    row.scale_y = 0.55
    row.enabled = False
    row.label(text=text, translate=False)


def _cli_canvas_option_area(box, scene, label_factor, context=None, task_running=False):
    box.separator()
    opt_split = _form_split(box, label_factor, "画布选项", context=context)
    opt_row = opt_split.row(align=True)
    opt_row.enabled = not task_running
    opt_row.prop(
        scene,
        "jimeng_cli_canvas_enabled",
        text="指定画布直传（同步本地客户端）",
        translate=False,
    )

    if not getattr(scene, "jimeng_cli_canvas_enabled", False):
        return

    cli_box = box.box()
    cli_box.enabled = not task_running
    sel_split = _form_split(cli_box, label_factor, "目标画布", context=context)
    sel_row = sel_split.row(align=True)
    sel_row.prop(scene, "jimeng_cli_canvas_select", text="")
    sel_row.operator("jimeng.refresh_cli_canvases", text="", icon="FILE_REFRESH")
    web_btn = sel_row.row(align=True)
    web_btn.enabled = bool(str(getattr(scene, "jimeng_cli_canvas_target", "") or "").strip())
    web_btn.operator("jimeng.open_cli_canvas_web", text="", icon="URL")

    id_split = _form_split(cli_box, label_factor, "画布 ID/链接", context=context)
    id_split.prop(scene, "jimeng_cli_canvas_target", text="")

    status_text = str(getattr(scene, "jimeng_cli_canvas_status", "") or "").strip()
    if status_text:
        if any(tok in status_text for tok in ("上传失败", "失败", "无效", "未登录", "未检测到", "超时")):
            _error_row(cli_box, status_text)
        else:
            _hint_row(cli_box, label_factor, status_text)
    else:
        _hint_row(cli_box, label_factor, "点「画布」将直传至该云端画布，本地即梦客户端打开即可同步")


def _browser_destination_area(box, scene, label_factor, context=None):
    box.separator()
    split = box.split(factor=label_factor, align=True)
    label = split.row(align=True)
    label.alignment = "RIGHT"
    label.label(text=variant.text("upload_to_dreamina"), translate=False)
    action = split.row(align=True)
    action.scale_y = 1.25
    action.enabled = state.destination_actions_ready(scene)
    action.prop_enum(
        scene,
        "jimeng_destination_actions",
        "GENERATE",
        text=variant.text("generate"),
        translate=False,
    )
    canvas_label = (
        "直传画布"
        if getattr(scene, "jimeng_cli_canvas_enabled", False)
        else variant.text("canvas")
    )
    action.prop_enum(
        scene,
        "jimeng_destination_actions",
        "CANVAS",
        text=canvas_label,
        translate=False,
    )


def _preview_action_area(box, scene, label_factor, preview_ready, task_running=False):
    split = box.split(factor=label_factor, align=True)
    split.separator()
    action = split.row(align=True)
    action.enabled = bool(preview_ready and not task_running)
    action.prop_enum(
        scene,
        "jimeng_panel_actions",
        "PREVIEW",
        text=variant.text("preview"),
        translate=False,
    )


def _camera_preview_action(action_row, scene, preview_ready, task_running=False):
    preview = action_row.row(align=True)
    preview.enabled = bool(preview_ready and not task_running)
    preview.prop_enum(
        scene,
        "jimeng_panel_actions",
        "PREVIEW",
        text="",
        icon="PLAY",
        translate=False,
    )


class VIEW3D_PT_jimeng_uploader(bpy.types.Panel):
    bl_label = PANEL_TITLE_INDENT + variant.APP_NAME
    bl_idname = "VIEW3D_PT_jimeng_uploader"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = variant.SIDEBAR_CATEGORY
    bl_ui_units_x = 24

    def draw(self, context):
        layout = self.layout
        scene = context.scene

        box = layout.column()
        box.use_property_split = False
        label_factor = _label_factor(context)

        _mode_row(box, scene, label_factor, context)

        mode = scene.jimeng_uploader_mode
        if mode == "EXISTING":
            _hint_row(
                box,
                label_factor,
                variant.text("upload_limit", size=scene.jimeng_dcc_file_size_label),
            )

            video_split = _form_split(box, label_factor, variant.text("choose_video_file"), context=context)
            video_split.prop(scene, "jimeng_video_path", text="")
        else:
            _hint_row(
                box,
                label_factor,
                variant.text("upload_limit", size=scene.jimeng_dcc_file_size_label),
            )

            camera_split = _form_split(box, label_factor, variant.text("camera"), context=context)
            camera_split.prop(scene, "jimeng_camera", text="")

            resolution_split = _form_split(box, label_factor, variant.text("resolution"), context=context)
            resolution_split.prop(scene, "jimeng_resolution", text="")

            split_mode = bool(getattr(scene, "jimeng_split_enabled", False))
            split_toggle = _form_split(box, label_factor, "渲染模式", context=context)
            split_toggle.prop(scene, "jimeng_split_enabled", text="开启拆段渲染（超30s自动分段）", translate=False)

            if split_mode:
                split_frame_split = _form_split(box, label_factor, "总帧范围", context=context)
                split_frame_row = split_frame_split.row(align=True)
                split_frame_row.prop(scene, "jimeng_split_start", text="")
                split_frame_row.prop(scene, "jimeng_split_end", text="")
                split_frame_row.operator(
                    "jimeng.use_scene_split_range",
                    text="",
                    icon="FILE_REFRESH",
                )

                split_mode_split = _form_split(box, label_factor, "拆段方式", context=context)
                split_mode_row = split_mode_split.row(align=True)
                split_mode_row.prop(scene, "jimeng_split_mode", expand=True)

                min_f = operators.min_frame_limit(scene)
                max_f = operators.protocol_frame_limit(scene)
                if getattr(scene, "jimeng_split_mode", "FIXED") == "CUSTOM":
                    cut_split = _form_split(box, label_factor, "切分帧", context=context)
                    cut_row = cut_split.row(align=True)
                    cut_row.prop(scene, "jimeng_split_cut_points", text="")
                    cut_row.operator(
                        "jimeng.detect_split_cut_points",
                        text="甩镜识别",
                        icon="SHADERFX",
                    )
                    _hint_row(box, label_factor, "逗号分隔切分帧（如 477, 1135, 1400），留空按单段")
                else:
                    chunk_split = _form_split(box, label_factor, "每段帧数", context=context)
                    chunk_split.prop(scene, "jimeng_split_chunk_frames", text="")
                    _hint_row(box, label_factor, "单段范围 {0}–{1} 帧（即梦单次最长 30s）".format(min_f, max_f))

                overlap_split = _form_split(box, label_factor, "段间重叠", context=context)
                overlap_split.prop(scene, "jimeng_split_overlap_frames", text="")
                _hint_row(box, label_factor, "相邻两段重叠帧数（0=无重叠；建议 6–12 帧用于动态模糊拼接）")
            else:
                frame_split = _form_split(box, label_factor, variant.text("frame_range"), context=context)
                frame_row = frame_split.row(align=True)
                frame_row.prop(scene, "jimeng_frame_start", text="")
                frame_row.prop(scene, "jimeng_frame_end", text="")
                frame_row.prop_enum(
                    scene,
                    "jimeng_panel_actions",
                    "SYNC_FRAME_RANGE",
                    text="",
                    icon="FILE_REFRESH",
                    translate=False,
                )

                _hint_row(box, label_factor, variant.text("max_frames", count=scene.jimeng_frame_limit_display))
                total_scene_frames = operators.selected_camera_frame_count(scene)
                if total_scene_frames > operators.protocol_frame_limit(scene):
                    _hint_row(
                        box,
                        label_factor,
                        "场景共 {0} 帧，开启“拆段渲染”可自动分段".format(total_scene_frames),
                    )

            audio_split = _form_split(box, label_factor, "音频", context=context)
            has_vse_audio = viewport_render.scene_has_audible_vse_audio(scene)
            audio_label = (
                "导出场景音频（已检测到 VSE 音轨）"
                if has_vse_audio
                else "导出场景音频（当前无 VSE 音轨）"
            )
            audio_split.prop(scene, "jimeng_include_audio", text=audio_label, translate=False)

            icon = "TRIA_DOWN" if scene.jimeng_default_params_expanded else "TRIA_RIGHT"
            params_row = box.row(align=True)
            params_row.alignment = "LEFT"
            params_title = " ".join(_label_lines(variant.text("default_params")))
            params_row.prop(
                scene,
                "jimeng_default_params_expanded",
                text=params_title,
                icon=icon,
                emboss=False,
                translate=False,
            )
            if scene.jimeng_default_params_expanded:
                protocol_split = box.split(factor=label_factor, align=True)
                protocol_split.separator()
                protocol_box = protocol_split.box()
                row = protocol_box.row()
                row.enabled = False
                row.label(text=variant.text("frame_rate"), translate=False)
                row.label(text="{0}fps".format(scene.jimeng_dcc_fps), translate=False)
                row = protocol_box.row()
                row.enabled = False
                row.label(text=variant.text("format"), translate=False)
                row.label(
                    text="{0} {1}".format(
                        scene.jimeng_dcc_container_format,
                        scene.jimeng_dcc_codec,
                    ),
                    translate=False,
                )
                row = protocol_box.row()
                row.enabled = False
                row.label(text=variant.text("preview_mode"), translate=False)
                row.label(text=variant.text("preview_mode_auto"), translate=False)

            output_split = _form_split(box, label_factor, variant.text("output_to"), context=context)
            output_split.prop(scene, "jimeng_output_dir", text="")

        task_state = getattr(scene, "jimeng_task_state", "IDLE")
        task_running = task_state == "RUNNING"
        preview_path = bpy.path.abspath(getattr(scene, "jimeng_video_path", "") or "")
        preview_ready = bool(preview_path and os.path.exists(preview_path))
        if mode != "EXISTING":
            preview_ready = preview_ready and state.link_is_current(scene)

        if mode == "EXISTING":
            _preview_action_area(
                box,
                scene,
                label_factor,
                preview_ready=preview_ready,
                task_running=task_running,
            )
        elif getattr(scene, "jimeng_split_enabled", False):
            segments = operators.current_split_segments(scene)
            split_results = operators.load_split_results(scene)
            seg_map = split_results.get("segments", {}) if isinstance(split_results, dict) else {}
            batch_dir = split_results.get("batch_dir", "") if isinstance(split_results, dict) else ""
            too_short = operators.split_range_too_short(scene)
            seg_valid, seg_err = operators.validate_split_segments(
                segments,
                operators.protocol_frame_limit(scene),
                operators.min_frame_limit(scene),
            )

            row = _action_row(box, label_factor=label_factor)
            main_action = row.row(align=True)
            main_action.enabled = bool(scene.jimeng_camera) and not too_short and seg_valid and not task_running
            main_action.operator(
                "jimeng.render_split_all",
                text="拆段渲染全部（共 {0} 段）".format(len(segments)),
                translate=False,
            )
            dir_btn = row.row(align=True)
            dir_btn.enabled = bool(batch_dir and os.path.isdir(batch_dir)) and not task_running
            dir_btn.operator("jimeng.open_split_output_dir", text="", icon="FOLDER_REDIRECT")

            if too_short:
                _button_hint_row(
                    box,
                    variant.text(
                        "min_frames_hint",
                        count=operators.min_frame_limit(scene),
                        seconds=dcc_config.DEFAULT_MIN_DURATION_SECONDS,
                    ),
                )
            elif not seg_valid and seg_err:
                _error_row(box, seg_err)

            fps_val = float(max(1, int(getattr(scene, "jimeng_dcc_fps", dcc_config.DEFAULT_FPS) or dcc_config.DEFAULT_FPS)))
            _cli_canvas_option_area(box, scene, label_factor, context=context, task_running=task_running)
            seg_container = box.box()
            for idx, seg_s, seg_e in segments:
                dur = (seg_e - seg_s + 1) / fps_val
                info = seg_map.get(str(idx), {}) if isinstance(seg_map, dict) else {}
                seg_path = bpy.path.abspath(info.get("video_path", "") or "")
                seg_ready = bool(
                    seg_path
                    and os.path.isfile(seg_path)
                    and int(info.get("start", -1)) == int(seg_s)
                    and int(info.get("end", -1)) == int(seg_e)
                )
                status_text = (
                    "已就绪 {0}".format(dcc_config.format_bytes(os.path.getsize(seg_path)))
                    if seg_ready
                    else "待渲染"
                )
                seg_row = seg_container.row(align=True)
                seg_row.label(
                    text="#{0} {1}-{2} ({3:.1f}s) · {4}".format(idx, seg_s, seg_e, dur, status_text),
                    translate=False,
                )

                ren_btn = seg_row.row(align=True)
                ren_btn.enabled = bool(scene.jimeng_camera) and not too_short and seg_valid and not task_running
                op_r = ren_btn.operator("jimeng.render_split_segment", text="", icon="RENDER_ANIMATION")
                op_r.segment_index = idx

                play_btn = seg_row.row(align=True)
                play_btn.enabled = seg_ready and not task_running
                op_p = play_btn.operator("jimeng.preview_split_segment", text="", icon="PLAY")
                op_p.segment_index = idx

                gen_btn = seg_row.row(align=True)
                gen_btn.enabled = seg_ready and not task_running
                op_g = gen_btn.operator("jimeng.upload_split_segment", text="生成", translate=False)
                op_g.segment_index = idx
                op_g.target = "generate"

                cvs_btn = seg_row.row(align=True)
                cvs_btn.enabled = seg_ready and not task_running
                op_c = cvs_btn.operator("jimeng.upload_split_segment", text="画布", translate=False)
                op_c.segment_index = idx
                op_c.target = "canvas"
        else:
            row = _action_row(box, label_factor=label_factor)
            main_action = row.row(align=True)
            frame_too_short = operators.selected_ui_frame_range_too_short(scene)
            main_enabled = bool(scene.jimeng_camera) and not frame_too_short
            main_action.enabled = main_enabled and not task_running
            main_action.prop_enum(
                scene,
                "jimeng_panel_actions",
                "RENDER",
                text=variant.text("render"),
                translate=False,
            )
            _camera_preview_action(
                row,
                scene,
                preview_ready=preview_ready,
                task_running=task_running,
            )

        if mode != "EXISTING" and not getattr(scene, "jimeng_split_enabled", False) and operators.selected_ui_frame_range_too_short(scene):
            _button_hint_row(
                box,
                variant.text(
                    "min_frames_hint",
                    count=operators.min_frame_limit(scene),
                    seconds=dcc_config.DEFAULT_MIN_DURATION_SECONDS,
                ),
            )

        if task_state == "FAILED":
            _error_row(box, getattr(scene, "jimeng_error_message", ""))

        if mode == "EXISTING" or not getattr(scene, "jimeng_split_enabled", False):
            _cli_canvas_option_area(box, scene, label_factor, context=context, task_running=task_running)
            _browser_destination_area(box, scene, label_factor, context=context)


CLASSES = (VIEW3D_PT_jimeng_uploader,)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
