# 即梦 Seedance 2.5 预览渲染上传器（无帧范围上限版）

基于 Blender 插件 `jimeng_blender_uploader` (v2.0.0) 移除本地帧范围上限（原为 720 帧 / 30 秒）的自定义版本，支持在 Blender 中同步并导出任意长帧范围（如 2017 帧 / 84 秒一镜到底工程）的视频至即梦 / Dreamina。

## 快速安装（推荐）

前往本仓库 **[Releases](../../releases)** 下载完整安装包 **`jimeng_blender_uploader.zip`**（已内置 macOS Apple Silicon & Intel `ffmpeg`）：

1. 打开 Blender，进入 `编辑 (Edit) > 偏好设置 (Preferences) > 插件 (Add-ons)`。
2. 点击右上角 `从磁盘安装... (Install from Disk...)`，选择下载的 `jimeng_blender_uploader.zip`。
3. 勾选启用 **`即梦 Seedance 2.5 预览渲染上传器`**。
4. 在 `3D 视图 > 侧边栏 (N 键) > Jimeng` 打开插件面板。

## 本版主要改动

- [dcc_config.py](jimeng_blender_uploader/dcc_config.py)：移除 `validate_frame_range()` 中的 `max_frame_num` 上限拦截（保留 `start <= end` 与 `min_frame_num` 校验）。
- [operators.py](jimeng_blender_uploader/operators.py)：移除 `selected_frame_range()` 的最大帧数报错以及 `clamp_frame_range()` 的自动截断。
- [panel.py](jimeng_blender_uploader/panel.py)：侧边栏提示文本更新为 `帧范围无上限`。

## 注意事项

- 本仓库 Git 源码不包含约 119 MB 的内置 `ffmpeg` 二进制文件，开箱即用的完整压缩包请从 **Releases** 下载。
- 已解除本地 Blender 插件端的帧范围上限；上传到即梦网页端时，平台服务端仍可能存在视频体积（默认最大 200M）或时长限制。
- 插件内「相机渲染」模式导出的视口预览视频不含 VSE 音轨；如需携带配音，可先用 Blender 渲染本地 MP4 后切换到插件「本地上传」模式导入。
