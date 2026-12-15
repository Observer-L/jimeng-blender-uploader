# 即梦 Seedance 2.5 预览渲染上传器（增强版）

基于 Blender 插件 `jimeng_blender_uploader` (v2.0.0) 的增强版本：在严格遵守即梦平台 **单段最长 30 秒 / 720 帧** 协议限制的基础上，新增 **超长动画自动拆段渲染**、**VSE 音频同步导出（AAC）** 以及 **默认选中当前场景相机** 功能。

## 快速安装（推荐）

前往本仓库 **[Releases](../../releases)** 下载完整安装包 **`jimeng_blender_uploader.zip`**（已内置 macOS Apple Silicon & Intel `ffmpeg`）：

1. 打开 Blender，进入 `编辑 (Edit) > 偏好设置 (Preferences) > 插件 (Add-ons)`。
2. 点击右上角 `从磁盘安装... (Install from Disk...)`，选择下载的 `jimeng_blender_uploader.zip`。
3. 勾选启用 **`即梦 Seedance 2.5 预览渲染上传器`**。
4. 在 `3D 视图 > 侧边栏 (N 键) > Jimeng` 打开插件面板。

---

## 相比原版 v2.0.0 的新增功能与修改

| 功能 / 修改项 | 具体行为说明 | 涉及文件 |
| --- | --- | --- |
| **拆段渲染（超 30s 自动分段）** | 面板新增「开启拆段渲染（超30s自动分段）」开关：支持同步任意长总帧范围（如 `1–2017` 帧）与自定义每段帧数（`44–720` 帧）；若尾段不足 `44` 帧会自动向前段借帧均衡；点击「拆段渲染全部」按顺序输出至带时间戳的 `*_parts` 子目录；分段列表支持**单段重渲**、**播放预览**、**一键上传至「生成 / 画布」**及打开输出目录 | [__init__.py](jimeng_blender_uploader/__init__.py) · [operators.py](jimeng_blender_uploader/operators.py) · [panel.py](jimeng_blender_uploader/panel.py) · [viewport_render.py](jimeng_blender_uploader/viewport_render.py) |
| **携带 VSE 音频渲染（单段 + 拆段精准切音）** | 面板新增默认勾选的「导出场景音频」开关及实时 VSE 音轨检测提示；渲染每一段时按起止帧调用 `bpy.ops.sound.mixdown` 提取对应区间音频，由内置 `ffmpeg` 混流为 **`H.264 + AAC (48kHz / stereo / 192k)`** MP4，并通过 `-shortest` 严格对齐帧时长（确保 720 帧分段不超 `30.00s`）；无音轨或静音场景自动跳过 | [viewport_render.py](jimeng_blender_uploader/viewport_render.py) · [__init__.py](jimeng_blender_uploader/__init__.py) · [state.py](jimeng_blender_uploader/state.py) · [operators.py](jimeng_blender_uploader/operators.py) · [panel.py](jimeng_blender_uploader/panel.py) |
| **默认选中当前场景相机** | 打开工程、初始化插件或直接点击渲染且未手选相机时，自动选中激活的 `scene.camera`（无激活相机时回退至场景首个相机），且不会覆盖用户之后手动切换的其他相机 | [operators.py](jimeng_blender_uploader/operators.py) · [viewport_render.py](jimeng_blender_uploader/viewport_render.py) |
| **单段 720 帧（30 秒）协议上限校验** | 单段模式与拆段单段帧数均受 `44–720` 帧（或远端协议 `max_frame_num`）约束；当场景总帧数超过上限时，单段模式下方会给出提示引导开启拆段渲染，避免超长视频上传被拒 | [dcc_config.py](jimeng_blender_uploader/dcc_config.py) · [operators.py](jimeng_blender_uploader/operators.py) · [panel.py](jimeng_blender_uploader/panel.py) |

---

## 拆段 + 音频使用步骤

1. 打开 `3D 视图 > 侧边栏 (N 键) > Jimeng`，插件会自动选中当前激活的场景相机。
2. 若场景总长度超过 `720` 帧（例如 `1–2017` 帧），勾选 **「开启拆段渲染（超30s自动分段）」**。
3. 核对或刷新 **总帧范围**，并设置 **每段帧数**（默认 `720` 帧 = `30.0s`，可选 `44–720`）。
4. 确认 **「导出场景音频」** 已勾选（若序列编辑器 VSE 中有未静音音轨，会自动识别并展示状态）。
5. 点击 **「拆段渲染全部（共 N 段）」**，等待依次生成独立 MP4 分段。
6. 在下方分段列表中可直接对任意分段执行 **重渲此段**、**播放预览**，或一键点击 **「生成」 / 「画布」** 导入即梦网页端。

## 注意事项

- 本仓库 Git 源码不包含约 119 MB 的内置 `ffmpeg` 二进制文件，开箱即用的完整压缩包请从 **Releases** 下载。
- 单段上传体积仍受即梦服务端协议限制（默认最大 `200M`）。
- 原包内部说明文档保留在 [jimeng_blender_uploader/README.md](jimeng_blender_uploader/README.md)。
