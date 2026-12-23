# 即梦 Seedance 2.5 预览渲染上传器（增强版）

基于 Blender 插件 `jimeng_blender_uploader` (v2.0.0) 的增强版本：在严格遵守即梦平台 **单段最长 30 秒 / 720 帧** 协议限制的基础上，新增 **指定画布直传（可选，支持同步本地即梦 AI 客户端）**、**超长动画拆段渲染（含自定义切点 / 一键甩镜识别 / 段间重叠帧）**、**VSE 音频同步导出（AAC，含 Blender 5.x 静音兜底混音）** 以及 **默认选中当前场景相机** 功能。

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
| **指定画布直传（可选 · 同步本地即梦 AI 客户端）** | 面板新增可选开关 **「画布选项 → 指定画布直传（同步本地客户端）」**（默认关闭，保持原浏览器导入流程不变）。<br>勾选后可通过本机 `dreamina-canvas` CLI 一键拉取云端画布列表下拉选择，或直接粘贴画布链接 / UUID 并持久化记忆；单段模式、本地视频模式及拆段列表中的「画布」按钮均改为后台线程直传至目标云端画布并自动挂载为视频节点（不卡顿界面，不依赖浏览器标签页焦点），在**本地即梦 AI 客户端**打开该画布即可实时同步 | [canvas_cli.py](jimeng_blender_uploader/canvas_cli.py) · [__init__.py](jimeng_blender_uploader/__init__.py) · [operators.py](jimeng_blender_uploader/operators.py) · [panel.py](jimeng_blender_uploader/panel.py) |
| **拆段渲染（等长 / 自定义切点 / 甩镜识别）** | 面板新增「开启拆段渲染（超30s自动分段）」开关，支持两种拆段方式：<br>1. **等长拆段（默认）**：按 `每段帧数`（`44–720`）均分并自动均衡过短尾段；<br>2. **自定义切点**：填入逗号分隔帧号（如 `477, 1135, 1400`），或点击一键 **「甩镜识别」**（动态规划分析相机角速度，优先在高速甩镜/动态模糊处推荐切点并保持每段 `<= 720` 帧）。<br>支持批渲染至 `*_parts` 子目录、单段重渲、逐段播放预览与一键传「生成 / 画布」 | [__init__.py](jimeng_blender_uploader/__init__.py) · [operators.py](jimeng_blender_uploader/operators.py) · [panel.py](jimeng_blender_uploader/panel.py) · [viewport_render.py](jimeng_blender_uploader/viewport_render.py) |
| **段间重叠帧数（`0–60` 帧）** | 两种拆段方式均支持设置段间重叠（默认 `0`），设置如 `10` 帧时自动平分到前段末尾与后段开头，同时保证每段总帧数仍不超 `720` 帧，便于后期用极短叠化与定向动态模糊平滑拼接 | [__init__.py](jimeng_blender_uploader/__init__.py) · [operators.py](jimeng_blender_uploader/operators.py) · [panel.py](jimeng_blender_uploader/panel.py) |
| **携带 VSE 音频渲染（单段 + 拆段精准切音 + Blender 5.x 兜底）** | 面板新增默认勾选的「导出场景音频」开关及实时 VSE 音轨检测提示；渲染每一段时按起止帧调用 `bpy.ops.sound.mixdown` 提取对应区间音频（并在检测到 Blender 5.x `mixdown` 输出静音时自动切换内置 `ffmpeg` 对 VSE 音轨按起止帧精准直混），最终混流为 **`H.264 + AAC (48kHz / stereo / 192k)`** MP4，并通过 `-shortest` 严格对齐帧时长（确保 720 帧分段不超 `30.00s`）；无音轨或静音场景自动跳过 | [viewport_render.py](jimeng_blender_uploader/viewport_render.py) · [__init__.py](jimeng_blender_uploader/__init__.py) · [state.py](jimeng_blender_uploader/state.py) · [operators.py](jimeng_blender_uploader/operators.py) · [panel.py](jimeng_blender_uploader/panel.py) |
| **默认选中当前场景相机** | 打开工程、初始化插件或直接点击渲染且未手选相机时，自动选中激活的 `scene.camera`（无激活相机时回退至场景首个相机），且不会覆盖用户之后手动切换的其他相机 | [operators.py](jimeng_blender_uploader/operators.py) · [viewport_render.py](jimeng_blender_uploader/viewport_render.py) |
| **单段 720 帧（30 秒）协议上限校验** | 单段模式与拆段单段帧数均受 `44–720` 帧（或远端协议 `max_frame_num`）约束；当场景总帧数超过上限时，单段模式下方会给出提示引导开启拆段渲染，避免超长视频上传被拒 | [dcc_config.py](jimeng_blender_uploader/dcc_config.py) · [operators.py](jimeng_blender_uploader/operators.py) · [panel.py](jimeng_blender_uploader/panel.py) |

---

## 拆段 + 平滑拼接 + 音频使用步骤

1. 打开 `3D 视图 > 侧边栏 (N 键) > Jimeng`，插件会自动选中当前激活的场景相机。
2. 若场景总长度超过 `720` 帧，勾选 **「开启拆段渲染（超30s自动分段）」**并核对 **总帧范围**。
3. **选择拆段方式**：
   - 常规分段可选 **「等长拆段」**（默认每段 `720` 帧）；
   - 需要一镜到底无缝拼接时，可切到 **「自定义切点」** 点击 **「甩镜识别」**（自动按高速转场切分，并建议设置 `6–12` 帧 **段间重叠**）。
4. 确认 **「导出场景音频」** 已勾选（若 VSE 中有未静音音轨会自动识别）。
5. 点击 **「拆段渲染全部（共 N 段）」** 生成独立 MP4 分段，在下方分段列表中即可逐段重渲、预览或直接点击 **「生成」 / 「画布」** 上传即梦网页端；如需直接传至指定画布并在本地即梦 AI 客户端同步查看，勾选 **「指定画布直传（同步本地客户端）」** 并选择目标画布后点 **「画布」 / 「直传画布」** 即可。

## 注意事项

- 本仓库 Git 源码不包含约 119 MB 的内置 `ffmpeg` 二进制文件，开箱即用的完整压缩包请从 **Releases** 下载。
- 使用「指定画布直传」选项需本机已安装并登录 `dreamina-canvas` CLI（默认自动探测 `~/.local/bin/dreamina-canvas` 等路径，亦可通过环境变量 `DREAMINA_CANVAS_BIN` 指定）。
- 单段上传体积仍受即梦服务端协议限制（默认最大 `200M`）。
- 原包内部说明文档保留在 [jimeng_blender_uploader/README.md](jimeng_blender_uploader/README.md)。
