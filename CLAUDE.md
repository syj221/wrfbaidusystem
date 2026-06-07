# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目简介

WRF 气象数据百度地图可视化系统。通过 Web 界面配置 WRF 模拟参数，可选提交到超算运行，最终在百度地图上以彩色网格展示气象变量（温度、风速、气压、湿度）。

## 运行方式

```bash
# 启动 Web 服务（默认端口 8765）
python app.py

# 指定端口
PORT=8888 python app.py

# 百度地图 API Key 通过环境变量设置
BAIDU_MAP_AK=your_key python app.py

# 跳过启动时的可视化自动补全
WRF_SKIP_AUTO_VIZ=1 python app.py

# 命令行模式：直接处理 wrfout 文件生成 HTML 可视化
python wrfbaidumap.py -i ./wrfoutdata -o ./outdata

# 命令行模式：导出 GeoJSON
python wrfbaidumap.py -i ./wrfoutdata -o ./outdata -f geojson
```

依赖：`flask`, `pexpect`, `netCDF4`, `numpy`, `pyproj`

## 数据生命周期（重要！）

1. wrfout 原始 NetCDF 文件下载到 `wrfoutdata/{tag}/`（临时）
2. WRFVisualizer 读取并导出 JSON 到 `outdata/viz/{tag}/`
3. **wrfout 原始文件被立即删除**（仅在 viz 生成成功后）
4. 启动时 `_auto_generate_viz()` 扫描 `wrfoutdata/` 下残留文件，重复上述过程

Viz 目录是永久数据，命名规则：`{开始日期}_{结束日期}_lat{纬度}_lon{经度}`（人读名，非 hash）。

## 架构

### 三个文件的分工

| 文件 | 行数 | 职责 |
|------|------|------|
| `app.py` | ~1790 | Flask 服务、任务编排、SSH 会话管理、HTML 模板 |
| `wrfbaidumap.py` | ~930 | WRF 数据处理管线、坐标转换、JSON/GeoJSON 导出 |
| `wrf.sh` | ~820 | 超算 WRF 自动化脚本（通过 ENV 变量接收参数） |

### app.py 内部结构

```
1-48    导入、配置常量（DEFAULT_PARAMS、HPC 配置、全局 tasks 字典）
50-666  INDEX_HTML（内嵌首页模板 ~620 行 JS+CSS+HTML）
668-796 工具函数
799-824 HPC 异常类（HpcError → HpcConnectionError / HpcCommandError / HpcTimeoutError）
826-1158 HpcSession 类（SSH 连接、命令执行、base64 文件传输）
1160-1425 后台任务（_execute_task 状态机、SSE 回调、任务管理辅助函数）
1428-1693 Flask 路由（/ /submit /password /stream /visualize /api/viz-data /api/history /api/generate-viz）
1696-1817 入口（启动、_auto_generate_viz 后台线程）
```

### WRFVisualizer 数据管线（wrfbaidumap.py）

```
find_wrf_files() → extract_single_file_data() → _merge_to_time_series()
→ generate_grid_polygons() → export_viz_data() → {polygons, variables, meta}.json
```

关键方法：
- `process_multiple_files()` — 入口，遍历 wrfout 目录，合并时间序列
- `export_viz_data()` — 输出 `polygons.json`（网格多边形）、`variables.json`（变量时空数据）、`meta.json`（中心点/时间标签）
- `_calculate_sample_step()` — 自动采样控制多边形数量 ≈800 个

### 核心数据流

```
用户浏览器                    Flask (app.py)              超算 chaosuan
    │                             │                           │
    ├─ 配置参数 ──────────────► /submit                      │
    │                             ├─ 检查本地 wrfout 是否已有  │
    │                             ├─ 若无 → SSH 上传 wrf.sh    │
    │                             │   └─────────────────────► 执行 WPS+WRF
    │                             │   ◄────────────────────── 生成 wrfout_d02_*
    │  ◄── SSE /stream ──────────┤                           │
    │                             ├─ 下载 wrfout 到 wrfoutdata/{tag}/
    │                             ├─ WRFVisualizer.export_viz_data()
    │                             │   → outdata/viz/{tag}/*.json
    │                             ├─ 删除 wrfout（临时原始数据）
    │  ◄── 重定向 /visualize/{id} │
    │                             │
    ├─ 请求 JSON ─────────────► /api/viz-data/{id}/*
    ├─ 百度地图渲染多边形网格
    ├─ 侧边栏历史任务 ◄─────── /api/history
    ├─ 点击生成可视化 ◄─────── /api/generate-viz
```

### 任务状态机（_execute_task）

7 步流程：

| 步骤 | 阶段 | 说明 |
|------|------|------|
| 0 | check | 检查默认参数快速路径 |
| 1 | local | 检查本地 wrfout 是否覆盖 |
| 2 | password | 等待用户输入超算密码（最长 5 分钟） |
| 3 | transfer | SSH 连接 → 上传 wrf.sh |
| 4 | hpc_run | nohup 后台执行 WRF，轮询完成状态（最长 2 小时） |
| 5 | download | 下载 wrfout_d02_* 到 wrfoutdata/{tag}/ |
| 6 | viz | 生成可视化 → 删除 wrfout |

### HpcSession 关键细节

- **连接**：`ssh -tt` → 密码认证 → 二级菜单（Select server: 2 → Select account: 2）
- **文件上传**：`base64` 编码 → heredoc 分块写入 → `base64 -d` 解码（替代 SCP，因为 SCP 在前置菜单下无法工作）
- **文件下载**：`base64 < remote_file` → 捕获输出 → Python 端解码
- **自动重连**：`_reconnect(max_retries=3)` 指数退避（2s, 4s, 8s）
- **命令执行**：marker 协议（`echo ___CMD_DONE_xxx___`）精确捕获命令输出边界
- **stty -echo**：每个命令前执行 `stty -echo` 防止终端控制字符混入输出

### 两个 HTML 模板

- **`INDEX_HTML`**（app.py 内嵌，~620 行）— 首页：参数配置表单 + 百度地图选点 + 步骤进度面板 + 历史侧边栏
- **`templates/visualization.html`**（Jinja2，~350 行）— 结果展示页：变量切换、时间动画、网格点击详情

### 坐标转换链（三处同步）

WGS84 → GCJ02 → BD09，修改时需同步更新：

1. **前端 JS**（`INDEX_HTML` 内 `wgs84ToBd09()` / `bd09ToWgs84()` 等函数）
2. **`WRFVisualizer.wgs84_to_bd09()`**（`wrfbaidumap.py`，pyproj + 向量化）
3. 地图点击坐标先 BD09→WGS84 再提交给后端

### 关键辅助函数

| 函数 | 作用 |
|------|------|
| `wrfout_tag(params)` | 从 params 字典生成 `{开始}_{结束}_lat{纬度}_lon{经度}` 目录名 |
| `wrfout_dir_for_params(params)` | 返回 wrfout 数据子目录的完整路径 |
| `find_existing_viz(viz_id)` | 检查 `outdata/viz/{viz_id}/` 是否包含完整的 JSON 文件 |
| `find_viz_for_params(params)` | 检查是否已有对应参数的人读名 viz 目录 |
| `run_viz_export(viz_dir_name, ...)` | 调用 WRFVisualizer 处理 wrfout 并导出 JSON |
| `local_wrfout_covers(params)` | 检查本地 wrfout 文件是否覆盖请求参数 |
| `params_equal(a, b)` | 比较两组参数的关键字段是否一致 |

### /api/history 去重逻辑

按 `(start, end, round(lat, 1), round(lon, 1))` 分组，同一分组只保留第一条。即约 0.5 度范围内的相同时间段视为同一位置。

### 超算 SSH 连接细节

- 主机别名 `chaosuan`，实际 IP `202.195.239.23`
- 登录后需在菜单中选择 server=2 (log02), account=2 (self)
- 密码格式：固定密码 + 空格 + TOTP 令牌
- 使用 `HpcSession` 类统一管理连接生命周期，通过 base64 编码在 SSH 会话中传输文件（替代 SCP）
- 长任务（WRF 运行）通过 `nohup` 后台执行，复用同一 SSH 会话轮询完成状态

## 重要约定

- **`default` 符号链接**：始终指向 `outdata/viz/{默认参数对应的人读名目录}/`，由 `_auto_generate_viz()` 在启动时维护
- **wrfout 删除前提**：仅在 viz 生成成功后删除，避免数据丢失
- **SSE 协议**：`/stream/<task_id>` 返回 `data: {json}` 格式，含 status/current_step/log/logs 字段
- **参数精度**：`wrfout_tag()` 使用 Python 的 float 默认字符串表示，lat/lon 不一致会导致不同 viz 目录
