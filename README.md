# 即梦 Seedance 2.5 预览渲染上传器（拆段渲染 + VSE 音频版）

基于 Blender 插件 `jimeng_blender_uploader` (v2.0.0) 增强的自定义版本：保留即梦官方 **单段最长 30 秒 / 720 帧** 限制的同时，新增 **拆段渲染**、**默认选中当前场景相机** 以及 **VSE 音频同步导出（AAC）** 功能。

## 快速安装（推荐）

前往本仓库 **[Releases](../../releases)** 下载完整安装包 **`jimeng_blender_uploader.zip`**（已内置 macOS Apple Silicon & Intel `ffmpeg`）：

1. 打开 Blender，进入 `编辑 (Edit) > 偏好设置 (Preferences) > 插件 (Add-ons)`。
2. 点击右上角 `从磁盘安装... (Install from Disk...)`，选择下载的 `jimeng_blender_uploader.zip`。
3. 勾选启用 **`即梦 Seedance 2.5 预览渲染上传器`**。
4. 在 `3D 视图 > 侧边栏 (N 键) > Jimeng` 打开插件面板。

## 主要功能与改动

- **恢复单段 720 帧（30 秒）协议上限**（[dcc_config.py](jimeng_blender_uploader/dcc_config.py) · [operators.py](jimeng_blender_uploader/operators.py) · [panel.py](jimeng_blender_uploader/panel.py)）
  - 单段渲染严格校验并截断至 `44–720` 帧（或远端协议返回的 `max_frame_num`），避免导出超时长的视频导致即梦网页端拒收。
- **拆段渲染（超 30s 自动分段）**（[__init__.py](jimeng_blender_uploader/__init__.py) · [operators.py](jimeng_blender_uploader/operators.py) · [panel.py](jimeng_blender_uploader/panel.py) · [viewport_render.py](jimeng_blender_uploader/viewport_render.py)）
  - 勾选 `开启拆段渲染（超30s自动分段）` 后，可一键同步完整时间轴范围（如 `1–2017` 帧）并自定义每段帧数（`44–720` 帧）。
  - 自动按每段上限切分，若最后一段不足 `44` 帧会自动向前一段借帧均衡，保证每段合法。
  - 点击 **`拆段渲染全部`** 会在 `*_parts` 目录逐段生成 `part01_f0001-0720.mp4` 等独立文件；每段支持 **重渲此段**、**播放预览**、**一键上传至生成 / 画布** 以及打开输出文件夹。
- **默认选中当前场景相机**（[operators.py](jimeng_blender_uploader/operators.py) · [viewport_render.py](jimeng_blender_uploader/viewport_render.py)）
  - 插件初始化、加载工程或渲染前，当尚未选定相机时自动选中当前激活的 `scene.camera`（不影响后续手动切换其他相机）。
- **携带 VSE 音频渲染（单段 + 拆段精准切音）**（[viewport_render.py](jimeng_blender_uploader/viewport_render.py) · [__init__.py](jimeng_blender_uploader/__init__.py) · [state.py](jimeng_blender_uploader/state.py) · [panel.py](jimeng_blender_uploader/panel.py)）
  - 默认勾选 `导出场景音频`，渲染每一段时自动通过 `bpy.ops.sound.mixdown` 提取对应帧范围音频并由内置 `ffmpeg` 混流为 `H.264 + AAC (48kHz / stereo)` MP4（`-shortest` 严格对齐帧时长）；无音轨或静音场景会自动回退为纯视频导出。

## 注意事项

- 本仓库 Git 源码不包含约 119 MB 的内置 `ffmpeg` 二进制文件，开箱即用的完整压缩包请从 **Releases** 下载。
- 单段上传体积仍受即梦服务端协议限制（默认最大 `200M`）。
