#!/usr/bin/env python3
"""WRF 气象数据 Web 可视化系统"""

import json
import hashlib
import os
import re
import selectors
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pexpect
from flask import Flask, jsonify, render_template, render_template_string, request, Response, send_file
from werkzeug.exceptions import HTTPException

# 项目路径
BASE_DIR = Path(__file__).parent
WRFOUT_DIR = BASE_DIR / "wrfoutdata"
OUTPUT_DIR = BASE_DIR / "outdata"
VIZ_SCRIPT = BASE_DIR / "wrfautosystemmap.py"
WRF_CORE_SH = BASE_DIR / "wrf.sh"
WRF_LOCAL_GFS_SH = BASE_DIR / "wrf_local_gfs.sh"
WRF_HPC_ERA5_SH = BASE_DIR / "wrf_hpc_era5.sh"
WRF_HPC_GFS_SH = BASE_DIR / "wrf_hpc_gfs.sh"
DOMAIN_RE = re.compile(r"^d0[1-4]$")

# 默认参数（对应现有 wrfout 数据）
DEFAULT_PARAMS = {
    "start_year": 2025,
    "start_month": 4,
    "start_day": 1,
    "start_hour": 0,
    "end_year": 2025,
    "end_month": 4,
    "end_day": 4,
    "end_hour": 0,
    "ref_lat": 32.048,
    "ref_lon": 118.825,
}

# 物理参数方案预设
PHYSICS_PRESETS = {
    "默认通用": {
        "mp_physics": 8, "cu_physics": 0,
        "ra_lw_physics": 4, "ra_sw_physics": 4,
        "bl_pbl_physics": 1, "sf_sfclay_physics": 1,
        "sf_surface_physics": 2, "sf_urban_physics": 0,
        "num_soil_layers": 4, "num_land_cat": 21, "radt": 5,
    },
    "热带对流": {
        "mp_physics": 6, "cu_physics": 5,
        "ra_lw_physics": 4, "ra_sw_physics": 4,
        "bl_pbl_physics": 1, "sf_sfclay_physics": 1,
        "sf_surface_physics": 2, "sf_urban_physics": 0,
        "num_soil_layers": 4, "num_land_cat": 21, "radt": 5,
    },
    "冬季降雪": {
        "mp_physics": 16, "cu_physics": 0,
        "ra_lw_physics": 4, "ra_sw_physics": 4,
        "bl_pbl_physics": 2, "sf_sfclay_physics": 2,
        "sf_surface_physics": 2, "sf_urban_physics": 0,
        "num_soil_layers": 4, "num_land_cat": 21, "radt": 5,
    },
    "城市热岛": {
        "mp_physics": 8, "cu_physics": 0,
        "ra_lw_physics": 4, "ra_sw_physics": 4,
        "bl_pbl_physics": 7, "sf_sfclay_physics": 7,
        "sf_surface_physics": 4, "sf_urban_physics": 1,
        "num_soil_layers": 4, "num_land_cat": 21, "radt": 5,
    },
    "集合预报快速": {
        "mp_physics": 3, "cu_physics": 1,
        "ra_lw_physics": 1, "ra_sw_physics": 1,
        "bl_pbl_physics": 1, "sf_sfclay_physics": 1,
        "sf_surface_physics": 2, "sf_urban_physics": 0,
        "num_soil_layers": 4, "num_land_cat": 21, "radt": 10,
    },
}

# 兼容性校验规则: (条件字段, 值, 限制字段, 允许值列表)
PHYSICS_COMPAT_RULES = [
    ("bl_pbl_physics", 1, "sf_sfclay_physics", [1]),    # YSU → revMM5
    ("bl_pbl_physics", 2, "sf_sfclay_physics", [2]),    # MYJ → Eta
    ("bl_pbl_physics", 5, "sf_sfclay_physics", [5]),    # MYNN2 → MYNN
    ("bl_pbl_physics", 6, "sf_sfclay_physics", [5]),    # MYNN3 → MYNN
    ("bl_pbl_physics", 7, "sf_sfclay_physics", [7]),    # ACM2 → Pleim-Xiu
    ("sf_surface_physics", 4, "num_land_cat", [21]),    # Noah-MP → MODIS 21
    ("sf_urban_physics", 1, "sf_surface_physics", [2, 4]),  # UCM → Noah/Noah-MP
]

ASSIMILATION_SCHEMES = {
    "off": {"label": "关闭", "grid_fdda": 0, "guv": 0.0, "gt": 0.0, "gq": 0.0},
    "fdda_weak": {"label": "弱网格松弛", "grid_fdda": 1, "guv": 0.0001, "gt": 0.0001, "gq": 0.00001},
    "fdda_standard": {"label": "标准网格松弛", "grid_fdda": 1, "guv": 0.0003, "gt": 0.0003, "gq": 0.00003},
    "fdda_strong": {"label": "强网格松弛", "grid_fdda": 1, "guv": 0.0006, "gt": 0.0006, "gq": 0.00006},
}

# 物理参数可选值 (供前端使用)
PHYSICS_OPTIONS = {
    "mp_physics": {
        "label": "微物理方案", "values": {
            3: "WSM3 (简单冰相)", 6: "WSM6 (霰)", 8: "Thompson (双参,推荐)",
            10: "Morrison", 16: "WDM6 (双参暖雨)", 28: "Thompson aerosol-aware",
        },
    },
    "cu_physics": {
        "label": "积云对流", "values": {
            0: "关闭 (dx≤10km推荐)", 1: "Kain-Fritsch", 2: "Betts-Miller-Janjic",
            5: "Grell-3D", 6: "Tiedtke",
        },
    },
    "ra_lw_physics": {
        "label": "长波辐射", "values": {1: "RRTM", 4: "RRTMG (推荐)", 24: "New Goddard"},
    },
    "ra_sw_physics": {
        "label": "短波辐射", "values": {1: "Dudhia", 4: "RRTMG (推荐)", 24: "New Goddard"},
    },
    "bl_pbl_physics": {
        "label": "边界层方案", "values": {
            1: "YSU (需配revMM5)", 2: "MYJ (需配Eta)", 5: "MYNN2 (需配MYNN)",
            6: "MYNN3 (需配MYNN)", 7: "ACM2 (需配Pleim-Xiu)",
        },
    },
    "sf_sfclay_physics": {
        "label": "近地层方案", "values": {
            1: "revMM5 (配YSU)", 2: "Eta (配MYJ)", 5: "MYNN (配MYNN2/3)",
            7: "Pleim-Xiu (配ACM2)",
        },
    },
    "sf_surface_physics": {
        "label": "陆面过程", "values": {
            2: "Noah (推荐)", 3: "RUC", 4: "Noah-MP (需土地类型=21)",
        },
    },
    "sf_urban_physics": {
        "label": "城市冠层", "values": {
            0: "关闭", 1: "UCM (需Noah/Noah-MP)", 2: "BEP (多层冠层)", 3: "BEM (含建筑能量)",
        },
    },
    "num_soil_layers": {
        "label": "土壤层数", "values": {4: "4 (Noah)", 6: "6", 9: "9"},
    },
    "num_land_cat": {
        "label": "土地类型数", "values": {21: "21 (MODIS)", 20: "20 (MODIS旧版)", 24: "24 (USGS)"},
    },
    "radt": {
        "label": "辐射调用间隔(分钟)", "values": {5: "5 (默认)", 10: "10", 15: "15", 30: "30"},
    },
}

def validate_physics(params):
    """校验物理参数兼容性，返回 (is_valid, warnings)"""
    warnings = []
    for cond_field, cond_val, restrict_field, allowed in PHYSICS_COMPAT_RULES:
        actual_cond = params.get(cond_field)
        actual_restrict = params.get(restrict_field)
        if actual_cond == cond_val and actual_restrict is not None and actual_restrict not in allowed:
            cond_label = PHYSICS_OPTIONS.get(cond_field, {}).get("label", cond_field)
            restrict_label = PHYSICS_OPTIONS.get(restrict_field, {}).get("label", restrict_field)
            allowed_names = [PHYSICS_OPTIONS.get(restrict_field, {}).get("values", {}).get(v, str(v)) for v in allowed]
            warnings.append(f"{cond_label} 必须配合 {'/'.join(allowed_names)}")
    return len(warnings) == 0, warnings


# 超算配置
HPC_HOST = "chaosuan"
HPC_USER = "xjm_shaoyongjin"
HPC_REMOTE_DIR = "~/WRFwork"
WRF_EXECUTION_MODE = os.environ.get("WRF_EXECUTION_MODE", "hpc").strip().lower()
WRF_LOCAL_WORK_DIR = Path(os.environ.get("WRF_LOCAL_WORK_DIR", Path.home() / "wrf-macos" / "work"))
GFS_LOCAL_CACHE_DIR = Path(os.environ.get("GFS_LOCAL_CACHE_DIR", BASE_DIR / "gfs_cache"))
GFS_AVAILABILITY_LOOKBACK_HOURS = int(os.environ.get("GFS_AVAILABILITY_LOOKBACK_HOURS", "48"))
GFS_AUTO_HOURS = 72
GFS_DEFAULT_FILE_INTERVAL_HOURS = 6
GFS_DOWNLOAD_WORKERS = max(1, min(3, int(os.environ.get("GFS_DOWNLOAD_WORKERS", "3"))))
GFS_UPLOAD_WORKERS = max(1, min(2, int(os.environ.get("GFS_UPLOAD_WORKERS", "2"))))
GFS_UPLOAD_CHUNK_SIZE = max(64 * 1024, int(os.environ.get("GFS_UPLOAD_CHUNK_SIZE", str(1024 * 1024))))
GFS_UPLOAD_MIN_CHUNK_SIZE = 64 * 1024
GFS_UPLOAD_MAX_ATTEMPTS = max(1, int(os.environ.get("GFS_UPLOAD_MAX_ATTEMPTS", "3")))
GFS_REMOTE_LOCK_WAIT_SECONDS = max(10, int(os.environ.get("GFS_REMOTE_LOCK_WAIT_SECONDS", "180")))
GFS_REMOTE_LOCK_STALE_SECONDS = max(300, int(os.environ.get("GFS_REMOTE_LOCK_STALE_SECONDS", "300")))
HPC_LOG_POLL_SECONDS = max(10, int(os.environ.get("HPC_LOG_POLL_SECONDS", "15")))
HPC_TRANSFER_HOST = os.environ.get("HPC_TRANSFER_HOST", HPC_HOST)
HPC_TRANSFER_USER = os.environ.get("HPC_TRANSFER_USER", HPC_USER)
HPC_TRANSFER_BASE_DIR = os.environ.get("HPC_TRANSFER_BASE_DIR", "")

# 任务状态管理
tasks = {}
tasks_lock = threading.Lock()

app = Flask(__name__)


@app.errorhandler(Exception)
def json_error_response(exc):
    """API 和提交接口始终返回 JSON 错误，避免前端解析到 HTML 错误页。"""
    if request.path == "/submit" or request.path.startswith("/api/"):
        status = exc.code if isinstance(exc, HTTPException) else 500
        message = exc.description if isinstance(exc, HTTPException) else str(exc)
        return jsonify({"error": message or "服务器内部错误"}), status
    if isinstance(exc, HTTPException):
        return exc
    raise exc

# === HTML 模板 ===

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>WRF 气象数据可视化系统</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f0f2f5; color: #333; }
.header { background: linear-gradient(135deg, #1a73e8, #0d47a1); color: #fff; padding: 14px 24px; display: flex; justify-content: space-between; align-items: center; }
.header h1 { font-size: 20px; }
.header p { font-size: 13px; opacity: .85; }
.header-actions { display: flex; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }
.layout { display: flex; gap: 20px; max-width: 1400px; margin: 15px auto; padding: 0 15px; align-items: flex-start; }
.main { flex: 1; min-width: 0; }
.sidebar { width: 300px; flex-shrink: 0; }
.card { background: #fff; border-radius: 10px; box-shadow: 0 2px 8px rgba(0,0,0,.1); padding: 20px; margin-bottom: 15px; }
.card h2 { font-size: 16px; color: #1a73e8; border-bottom: 2px solid #e8eaf6; padding-bottom: 8px; margin-bottom: 12px; }
.form-row { display: flex; gap: 12px; margin-bottom: 12px; }
.form-group { flex: 1; }
.form-group label { display: block; font-size: 13px; font-weight: 600; margin-bottom: 4px; color: #555; }
.form-group input, .form-group select { width: 100%; padding: 8px 10px; border: 1px solid #ddd; border-radius: 6px; font-size: 14px; }
.form-group input:focus, .form-group select:focus { border-color: #1a73e8; outline: none; box-shadow: 0 0 0 2px rgba(26,115,232,.2); }
.btn { padding: 10px 24px; border-radius: 8px; font-size: 15px; font-weight: 600; border: none; cursor: pointer; transition: all .2s; }
.btn-primary { background: #1a73e8; color: #fff; }
.btn-primary:hover { background: #1557b0; }
.btn-primary:disabled { background: #93b8f0; cursor: not-allowed; }
.btn-secondary { background: #e8eaf6; color: #333; }
.btn-secondary:hover { background: #c5cae9; }
.btn-danger { background: #e53935; color: #fff; }
.btn-danger:hover { background: #c62828; }
.actions { display: flex; gap: 12px; align-items: center; margin-top: 16px; }
.hint { font-size: 12px; color: #888; }
/* Browse view */
#vizMap { width: 100%; height: 480px; border-radius: 8px; border: 1px solid #ddd; }
.viz-controls { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; flex-wrap: wrap; }
.viz-controls select, .viz-controls button { padding: 6px 12px; border-radius: 4px; font-size: 13px; }
.viz-controls select { border: 1px solid #ccc; }
.viz-controls button { background: #1a73e8; color: #fff; border: none; cursor: pointer; }
.viz-spacer { flex: 1 1 auto; min-width: 16px; }
.viz-info { font-size: 12px; color: #555; white-space: nowrap; }
.viz-stats { display: none; margin-bottom: 10px; padding: 8px 10px; border: 1px solid #d9e7ff; background: #f7fbff; border-radius: 8px; font-size: 12px; color: #333; line-height: 1.6; }
.viz-stats.active { display: block; }
.viz-stats strong { color: #1a73e8; margin-right: 8px; }
.legend { position: absolute; bottom: 20px; right: 20px; padding: 12px; background: rgba(255,255,255,.95); border-radius: 8px; box-shadow: 0 2px 15px rgba(0,0,0,.2); z-index: 1000; min-width: 180px; font-size: 12px; }
.legend-title { font-size: 13px; font-weight: 700; margin-bottom: 4px; }
.color-bar { height: 20px; width: 100%; margin: 4px 0; border-radius: 4px; border: 1px solid #ddd; }
/* Config view */
.pick-map { width: 100%; height: 360px; border-radius: 8px; border: 1px solid #ddd; cursor: crosshair; }
.coord-hint { display: flex; gap: 12px; margin-top: 6px; font-size: 12px; color: #666; }
.coord-hint span { background: #e3f2fd; padding: 2px 8px; border-radius: 4px; }
/* History */
.hist-item { display: block; padding: 8px 12px; border: 1px solid #e0e0e0; border-radius: 8px; margin-bottom: 8px; cursor: pointer; transition: all .2s; }
.hist-item:hover { background: #e3f2fd; border-color: #1a73e8; }
.hist-item-row { display: flex; justify-content: space-between; gap: 8px; align-items: flex-start; }
.hist-main { flex: 1; min-width: 0; }
.hist-delete { border: none; background: #ffebee; color: #c62828; border-radius: 6px; padding: 4px 8px; cursor: pointer; font-size: 12px; }
.hist-delete:hover { background: #ffcdd2; }
.hist-item .h-date { font-size: 13px; font-weight: 600; }
.hist-item .h-coord { font-size: 12px; color: #666; }
.hist-item .h-status { font-size: 11px; display: inline-block; padding: 1px 8px; border-radius: 10px; }
.hist-item .h-status.ok { background: #e8f5e9; color: #2e7d32; }
.hist-item .h-status.wait { background: #fff3e0; color: #e65100; }
.hist-empty { text-align: center; color: #999; font-size: 13px; padding: 20px 0; }
.running-item { display: block; padding: 8px 12px; border: 1px solid #d9e7ff; background: #f7fbff; border-radius: 8px; margin-bottom: 8px; cursor: pointer; text-decoration: none; color: inherit; }
.running-item:hover { border-color: #1a73e8; background: #eaf3ff; }
.running-title { font-size: 13px; font-weight: 700; }
.running-meta { font-size: 12px; color: #666; margin-top: 2px; }
/* New task button */
.new-task-btn { display: block; width: 100%; padding: 12px; background: #e8f5e9; border: 2px dashed #66bb6a; border-radius: 10px; color: #2e7d32; font-size: 15px; font-weight: 600; cursor: pointer; text-align: center; transition: all .2s; margin-top: 12px; }
.new-task-btn:hover { background: #c8e6c9; }
/* Status & Steps */
.steps { list-style: none; padding: 0; }
.steps li { display: flex; align-items: center; gap: 10px; padding: 8px 12px; margin-bottom: 4px; border-radius: 8px; font-size: 13px; background: #f5f5f5; }
.steps li.active { background: #e3f2fd; border-left: 4px solid #1a73e8; }
.steps li.done { background: #e8f5e9; border-left: 4px solid #66bb6a; }
.steps li.error { background: #ffebee; border-left: 4px solid #e53935; }
.step-icon { font-size: 16px; width: 24px; text-align: center; }
.step-label { flex: 1; }
.step-log { font-size: 11px; color: #888; }
/* Terminal */
.terminal { background: #1e1e1e; color: #d4d4d4; padding: 10px; border-radius: 8px; font-family: "SF Mono", "Menlo", monospace; font-size: 12px; max-height: 250px; overflow-y: auto; margin-top: 8px; display: none; }
.terminal.active { display: block; }
.log-line { padding: 1px 0; }
.log-time { color: #6a9955; margin-right: 8px; }
.log-ok { color: #4ec9b0; }
.log-warn { color: #dcdcaa; }
.log-err { color: #f48771; }
.log-cmd { color: #569cd6; }
/* Task Tab Bar */
.task-tab-bar { max-width: 1400px; margin: 0 auto 20px; padding: 0 15px; display: none; }
.task-tab-bar.active { display: block; }
.task-tabs { display: flex; gap: 4px; flex-wrap: wrap; margin-bottom: 8px; }
.task-tab { padding: 8px 16px; background: #e8eaf6; border-radius: 8px 8px 0 0; cursor: pointer; font-size: 13px; display: flex; align-items: center; gap: 8px; transition: all .2s; border: 1px solid transparent; border-bottom: none; }
.task-tab:hover { background: #d9ddf0; }
.task-tab.active { background: #fff; border-color: #e0e0e0; font-weight: 600; }
.task-tab .tab-close { margin-left: 4px; cursor: pointer; color: #999; font-size: 16px; line-height: 1; }
.task-tab .tab-close:hover { color: #e53935; }
.task-tab .tab-status { font-size: 14px; }
.task-detail { background: #fff; border-radius: 0 10px 10px 10px; box-shadow: 0 2px 8px rgba(0,0,0,.1); padding: 16px; display: none; }
.task-detail.active { display: block; }
.task-detail-actions { display: flex; gap: 8px; margin-top: 12px; }
/* Domain config rows */
.domain-config-row { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; padding: 6px 8px; background: #fff; border-radius: 6px; flex-wrap: wrap; }
.domain-tag { color: #fff; padding: 2px 8px; border-radius: 4px; font-size: 12px; font-weight: 700; }
.domain-dx-sel, .domain-num-input { padding: 4px 6px !important; font-size: 12px !important; width: 64px !important; }
.domain-edit-select { padding: 4px 6px; border: 1px solid #ddd; border-radius: 6px; font-size: 12px; }
.domain-grid-info { font-size: 12px; color: #555; }
/* Expert panel */
.expert-panel { background: #f8f9fa; border: 1px solid #e0e0e0; border-radius: 8px; padding: 16px; margin-bottom: 12px; }
.param-incompat select, .param-incompat input { border-color: #e53935 !important; box-shadow: 0 0 0 2px rgba(229,57,53,.2) !important; }
.compat-warning { background: #fff3e0; border-left: 4px solid #ff9800; padding: 8px 12px; border-radius: 4px; margin-top: 8px; font-size: 13px; color: #e65100; display: none; }
.compat-warning.show { display: block; }
.domain-preview { background: #e8f5e9; border: 1px solid #c8e6c9; border-radius: 8px; padding: 12px; margin-top: 12px; }
.cfl-ok { color: #2e7d32; }
.cfl-warn { color: #e65100; }
/* Modal */
.modal-overlay { position: fixed; top: 0; left: 0; right: 0; bottom: 0; background: rgba(0,0,0,.5); display: none; align-items: center; justify-content: center; z-index: 9999; }
.modal-overlay.active { display: flex; }
.modal { background: #fff; border-radius: 12px; padding: 30px; max-width: 450px; width: 90%; }
.modal h3 { margin-bottom: 12px; }
.modal input { width: 100%; padding: 10px 14px; border: 2px solid #ddd; border-radius: 8px; font-size: 16px; margin-bottom: 12px; }
.modal-actions { display: flex; gap: 8px; justify-content: flex-end; }
@media (max-width: 1000px) { .layout { flex-direction: column; } .sidebar { width: auto; } }
@media (max-width: 600px) { .form-row { flex-direction: column; } }
</style>
</head>
<body>

<div class="header">
    <div><h1>🌤 WRF 气象数据可视化系统</h1><p>配置参数 &middot; 超算模拟 &middot; 地图可视化</p></div>
</div>

<div class="layout">
    <div class="main">
        <!-- ====== 浏览模式：可视化结果 ====== -->
        <div class="card" id="viewBrowse">
            <div class="viz-controls">
                <select id="vizDomainSelect" onchange="onVizDomainChange()" style="display:none;"></select>
                <select id="vizVarSelect" onchange="onVizVarChange()"><option>加载中...</option></select>
                <select id="vizTimeSelect" onchange="onVizTimeChange()" style="display:none;"></select>
                <button id="vizAnimateBtn" onclick="toggleVizAnimate()" style="display:none;">▶ 播放</button>
                <button onclick="toggleVizGrids()">切换显示</button>
                <button onclick="showVizStats()">统计</button>
                <button onclick="fitVizView()">定位</button>
                <span class="viz-spacer"></span>
                <span id="headerInfo" class="viz-info"></span>
                <span id="vizTimeLabel" class="viz-info"></span>
            </div>
            <div id="vizStatsPanel" class="viz-stats"></div>
            <div style="position:relative;">
                <div id="vizMap"></div>
                <div id="vizEmpty" class="hist-empty" style="display:none;padding:40px 0;">暂无可视化数据<br><small>请先提交任务或放置 wrfout 文件</small></div>
                <div class="legend" id="vizLegend">
                    <div class="legend-title" id="vizLegendTitle">-</div>
                    <div class="color-bar" id="vizColorBar"></div>
                    <div id="vizLegendValues" style="font-size:11px;color:#666;"></div>
                </div>
            </div>
        </div>

        <!-- ====== 配置模式：参数面板 (默认隐藏) ====== -->
        <div class="card" id="viewConfig" style="display:none;">
            <h2>📝 新建模拟任务</h2>
            <form id="configForm" onsubmit="return false;">
                <div class="form-row">
                    <div class="form-group"><label>开始日期</label><input type="date" id="startDate"></div>
                    <div class="form-group"><label>开始时间 (UTC)</label><select id="startHour"><option value="00" selected>00:00</option><option value="06">06:00</option><option value="12">12:00</option><option value="18">18:00</option></select></div>
                </div>
                <div class="form-row">
                    <div class="form-group"><label>结束日期</label><input type="date" id="endDate"></div>
                    <div class="form-group"><label>结束时间 (UTC)</label><select id="endHour"><option value="00">00:00</option><option value="06" selected>06:00</option><option value="12">12:00</option><option value="18">18:00</option></select></div>
                </div>
                <div class="form-row">
                    <div class="form-group"><label>中心纬度 (WGS84)</label><input type="number" id="refLat" step="0.001" value="32.048"></div>
                    <div class="form-group"><label>中心经度 (WGS84)</label><input type="number" id="refLon" step="0.001" value="118.825"></div>
                </div>
                <div style="margin-bottom:12px;">
                    <label style="display:block;font-size:13px;font-weight:600;margin-bottom:4px;color:#555;">📍 点击/拖拽选择区域（拖拽画矩形定义范围）</label>
                    <div id="pickMap" class="pick-map">地图加载中...</div>
                    <div class="coord-hint"><span>中心纬度: <b id="mapLat">32.048</b></span><span>中心经度: <b id="mapLng">118.825</b></span></div>
                </div>
                <!-- 域名配置 -->
                <div style="background:#f8f9fa;border:1px solid #e0e0e0;border-radius:8px;padding:12px;margin-bottom:12px;">
                    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
                        <strong style="font-size:14px;">📐 嵌套区域</strong>
                        <button type="button" class="btn btn-secondary" onclick="addNestedDomain()" id="addDomainBtn" style="font-size:12px;padding:4px 10px;">+ 添加嵌套层</button>
                    </div>
                    <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px;font-size:12px;color:#555;">
                        <span>当前编辑层</span>
                        <select id="activeDomainLevel" class="domain-edit-select" onchange="drawAllDomainRects()">
                            <option value="1">D01</option>
                        </select>
                    </div>
                    <div id="domainConfigs">
                        <div class="domain-config-row" id="domainRow_1">
                            <span class="domain-tag" style="background:#1a73e8;">D01</span>
                            <label style="font-size:12px;">分辨率</label>
                            <select class="domain-dx-sel" data-level="1" onchange="onPerDomainChange()">
                                <option value="27000">27km</option><option value="15000">15km</option><option value="9000">9km</option>
                            </select>
                            <label style="font-size:12px;">e_we</label>
                            <input type="number" class="domain-num-input domain-e-sel" id="ewe_1" value="100" min="10" max="500" onchange="onDomainInputChange()">
                            <label style="font-size:12px;">e_sn</label>
                            <input type="number" class="domain-num-input domain-e-sel" id="esn_1" value="80" min="10" max="500" onchange="onDomainInputChange()">
                            <span class="domain-grid-info" id="d01Coverage" style="font-size:11px;color:#999;margin-left:auto;"></span>
                        </div>
                    </div>
                    <div class="domain-preview" style="margin-top:6px;">
                        <div id="cflInfo" style="font-size:12px;"></div>
                    </div>
                </div>
                <!-- 数据源 -->
                <div class="form-row">
                    <div class="form-group"><label>执行方式</label><select id="executionMode" onchange="onExecutionModeChange()"><option value="local">本地 Mac（GFS）</option><option value="hpc">超算（ERA5 / GFS）</option></select></div>
                    <div class="form-group"><label>数据源</label><select id="dataSource" onchange="onDataSourceChange()"><option value="era5">ERA5 (再分析)</option><option value="gfs">GFS (预报)</option></select></div>
                    <div class="form-group"><label>GFS文件间隔</label><select id="gfsFileIntervalHours"><option value="6" selected>6小时</option><option value="3">3小时</option><option value="1">1小时</option><option value="12">12小时</option><option value="24">24小时</option></select></div>
                    <div class="form-group"><label>同化方案</label><select id="assimilationScheme"><option value="off" selected>关闭</option><option value="fdda_weak">弱网格松弛</option><option value="fdda_standard">标准网格松弛</option><option value="fdda_strong">强网格松弛</option></select></div>
                </div>
                <!-- 物理方案 -->
                <div class="form-row">
                    <div class="form-group"><label>物理方案</label><select id="physicsPreset" onchange="onPresetChange()"><option value="默认通用">默认通用</option><option value="热带对流">热带对流</option><option value="冬季降雪">冬季降雪</option><option value="城市热岛">城市热岛</option><option value="集合预报快速">集合预报快速</option></select></div>
                    <div class="form-group" style="display:flex;align-items:flex-end;"><button type="button" class="btn btn-secondary" onclick="toggleExpertPanel()" id="expertToggle" style="width:auto;font-size:12px;padding:6px 12px;">展开专家面板 ▸</button></div>
                </div>
                <div class="expert-panel" id="expertPanel" style="display:none;">
                    <div class="form-row">
                        <div class="form-group" id="fg_mp_physics"><label>微物理</label><select id="mp_physics" onchange="onExpertChange()"></select></div>
                        <div class="form-group" id="fg_cu_physics"><label>积云对流</label><select id="cu_physics" onchange="onExpertChange()"></select></div>
                    </div>
                    <div class="form-row">
                        <div class="form-group" id="fg_ra_lw_physics"><label>长波辐射</label><select id="ra_lw_physics" onchange="onExpertChange()"></select></div>
                        <div class="form-group" id="fg_ra_sw_physics"><label>短波辐射</label><select id="ra_sw_physics" onchange="onExpertChange()"></select></div>
                    </div>
                    <div class="form-row">
                        <div class="form-group" id="fg_bl_pbl_physics"><label>边界层</label><select id="bl_pbl_physics" onchange="onExpertChange()"></select></div>
                        <div class="form-group" id="fg_sf_sfclay_physics"><label>近地层</label><select id="sf_sfclay_physics" onchange="onExpertChange()"></select></div>
                    </div>
                    <div class="form-row">
                        <div class="form-group" id="fg_sf_surface_physics"><label>陆面过程</label><select id="sf_surface_physics" onchange="onExpertChange()"></select></div>
                        <div class="form-group" id="fg_sf_urban_physics"><label>城市冠层</label><select id="sf_urban_physics" onchange="onExpertChange()"></select></div>
                    </div>
                    <div class="form-row">
                        <div class="form-group" id="fg_num_soil_layers"><label>土壤层数</label><select id="num_soil_layers" onchange="onExpertChange()"></select></div>
                        <div class="form-group" id="fg_num_land_cat"><label>土地类型</label><select id="num_land_cat" onchange="onExpertChange()"></select></div>
                    </div>
                    <div class="form-row">
                        <div class="form-group" id="fg_radt"><label>辐射间隔(min)</label><select id="radt" onchange="onExpertChange()"></select></div>
                        <div class="form-group" id="fg_num_metgrid_levels"><label>垂直层数</label><select id="num_metgrid_levels" onchange="onExpertChange()"><option value="38">38 (ERA5)</option><option value="34">34 (GFS)</option></select></div>
                    </div>
                    <div class="compat-warning" id="compatWarning"></div>
                </div>
            </form>
            <div class="actions">
                <button class="btn btn-primary" onclick="submitTask()">🚀 提交任务</button>
                <span id="retryNotice" style="display:none;margin-left:10px;color:#1565c0;font-size:13px;"></span>
                <button class="btn btn-secondary" onclick="closeConfigPanel()">取消</button>
                <span class="hint">提交后将在超算运行 WRF 模拟</span>
            </div>
        </div>
    </div>

    <div class="sidebar">
        <div class="card">
            <h2>📋 历史任务</h2>
            <div id="historyList"><div class="hist-empty">加载中...</div></div>
            <button class="new-task-btn" onclick="openConfigPage()">+ 新建任务</button>
        </div>
        <div class="card">
            <h2>⏱ 正在进行</h2>
            <div id="runningTaskList"><div class="hist-empty">加载中...</div></div>
        </div>
    </div>
</div>

<!-- ====== 底部任务 Tab 栏 ====== -->
<div class="task-tab-bar" id="taskBar">
    <div class="task-tabs" id="taskTabs"></div>
    <div class="task-detail" id="taskDetail">
        <div id="taskDetailSteps"></div>
        <div class="terminal" id="taskTerminal"><div id="terminalContent" style="white-space:pre-wrap;word-break:break-all;"></div></div>
        <div class="task-detail-actions">
            <button class="btn btn-danger btn-sm" onclick="cancelActiveTask()" id="cancelTaskBtn" style="display:none;font-size:13px;padding:6px 16px;">⏹ 结束任务</button>
            <button class="btn btn-primary btn-sm" onclick="viewTaskResult()" id="viewResultBtn" style="display:none;font-size:13px;padding:6px 16px;">📊 查看结果</button>
        </div>
    </div>
</div>

<!-- 密码模态框 -->
<div class="modal-overlay" id="passwordModal">
    <div class="modal">
        <h3>🔐 超算认证</h3>
        <p style="margin-bottom:8px;">请输入超算 <strong>chaosuan</strong> 登录密码：</p>
        <input type="password" id="hpcPassword" placeholder="输入超算密码" onkeydown="if(event.key==='Enter')confirmPassword()">
        <div class="modal-actions">
            <button class="btn btn-secondary" onclick="cancelPassword()">取消</button>
            <button class="btn btn-primary" onclick="confirmPassword()">确认</button>
        </div>
    </div>
</div>
<div class="modal-overlay" id="taskEndModal">
    <div class="modal">
        <h3 id="taskEndTitle">任务结束</h3>
        <p id="taskEndMessage" style="margin-bottom:12px;color:#555;"></p>
        <div class="modal-actions">
            <button class="btn btn-primary" id="taskEndResultBtn" onclick="viewTaskResult()" style="display:none;">查看结果</button>
            <button class="btn btn-secondary" onclick="window.location.href='/'">返回首页</button>
        </div>
    </div>
</div>

<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script>
// ==================== 全局状态 ====================
let currentTaskId = null;
let hpcPasswordCallback = null;
let pickMap = null, pickMarker = null;
let drawingRect = null, drawStart = null;
const DOMAIN_COLORS = ['#1a73e8','#e53935','#2e7d32','#ff9800'];
const DOMAIN_OVERLAYS = [];
let domainConfigs = [{dx:27000, dy:27000, e_we:100, e_sn:80, i_parent_start:1, j_parent_start:1, grid_ratio:1, centerLat:null, centerLng:null}];
let vizMap = null, vizGridData = null, vizVarData = null, vizMeta = null;
let vizDomainData = {}, vizVisibleDomains = [], vizTimeLabels = [];
let vizOverlays = [], vizBoundaryOverlays = [], vizCurrentVar = '', vizCurrentTime = 0, vizCurrentDomain = '', vizAnimTimer = null;
let activeTasks = {};  // {taskId: {status, logs, viz_url, es, ...}}
let selectedTaskId = null;
// 物理预设（前端同步后端）
const PHYSICS_PRESETS_JS = {
    "默认通用":{mp_physics:8,cu_physics:0,ra_lw_physics:4,ra_sw_physics:4,bl_pbl_physics:1,sf_sfclay_physics:1,sf_surface_physics:2,sf_urban_physics:0,num_soil_layers:4,num_land_cat:21,radt:5},
    "热带对流":{mp_physics:6,cu_physics:5,ra_lw_physics:4,ra_sw_physics:4,bl_pbl_physics:1,sf_sfclay_physics:1,sf_surface_physics:2,sf_urban_physics:0,num_soil_layers:4,num_land_cat:21,radt:5},
    "冬季降雪":{mp_physics:16,cu_physics:0,ra_lw_physics:4,ra_sw_physics:4,bl_pbl_physics:2,sf_sfclay_physics:2,sf_surface_physics:2,sf_urban_physics:0,num_soil_layers:4,num_land_cat:21,radt:5},
    "城市热岛":{mp_physics:8,cu_physics:0,ra_lw_physics:4,ra_sw_physics:4,bl_pbl_physics:7,sf_sfclay_physics:7,sf_surface_physics:4,sf_urban_physics:1,num_soil_layers:4,num_land_cat:21,radt:5},
    "集合预报快速":{mp_physics:3,cu_physics:1,ra_lw_physics:1,ra_sw_physics:1,bl_pbl_physics:1,sf_sfclay_physics:1,sf_surface_physics:2,sf_urban_physics:0,num_soil_layers:4,num_land_cat:21,radt:10},
};
const PHYSICS_OPTIONS_JS = {
    mp_physics:{3:'WSM3',6:'WSM6',8:'Thompson(推荐)',10:'Morrison',16:'WDM6',28:'Thompson aerosol'},
    cu_physics:{0:'关闭',1:'Kain-Fritsch',2:'BMJ',5:'Grell-3D',6:'Tiedtke'},
    ra_lw_physics:{1:'RRTM',4:'RRTMG(推荐)',24:'New Goddard'},
    ra_sw_physics:{1:'Dudhia',4:'RRTMG(推荐)',24:'New Goddard'},
    bl_pbl_physics:{1:'YSU',2:'MYJ',5:'MYNN2',6:'MYNN3',7:'ACM2'},
    sf_sfclay_physics:{1:'revMM5',2:'Eta',5:'MYNN',7:'Pleim-Xiu'},
    sf_surface_physics:{2:'Noah',3:'RUC',4:'Noah-MP'},
    sf_urban_physics:{0:'关闭',1:'UCM',2:'BEP',3:'BEM'},
    num_soil_layers:{4:'4',6:'6',9:'9'}, num_land_cat:{21:'21 MODIS',20:'20 MODIS旧',24:'24 USGS'},
    radt:{5:'5',10:'10',15:'15',30:'30'},
};
const COMPAT_RULES_JS = [
    ['bl_pbl_physics',1,'sf_sfclay_physics',[1]],['bl_pbl_physics',2,'sf_sfclay_physics',[2]],
    ['bl_pbl_physics',5,'sf_sfclay_physics',[5]],['bl_pbl_physics',6,'sf_sfclay_physics',[5]],
    ['bl_pbl_physics',7,'sf_sfclay_physics',[7]],['sf_surface_physics',4,'num_land_cat',[21]],
    ['sf_urban_physics',1,'sf_surface_physics',[2,4]],
];
const METERS_PER_DEG = 111320;
let expertExpanded = false;
let expertInitialized = false;

// ==================== 视图切换 ====================
function showView(view) {
    document.getElementById('viewBrowse').style.display = view==='browse'?'block':'none';
    document.getElementById('viewConfig').style.display = view==='config'?'block':'none';
    if (view==='config') setTimeout(()=>{ if(pickMap) pickMap.invalidateSize(); }, 100);
}
function openConfigPage() { window.open('/config', '_blank'); }
function openConfigPanel() {
    showView('config');
    if (!expertInitialized) {
        initExpertPanel();
        expertInitialized = true;
    }
    if(!pickMap) initPickMap(); else { setTimeout(()=>pickMap.invalidateSize(),100); onPerDomainChange(); }
}
function closeConfigPanel() {
    if (window.location.pathname === '/config') { window.location.href = '/'; return; }
    showView('browse');
}
function initDefaultDates() {
    const pad = n => String(n).padStart(2, '0');
    const now = new Date();
    const today = `${now.getFullYear()}-${pad(now.getMonth()+1)}-${pad(now.getDate())}`;
    const startDate = document.getElementById('startDate');
    const endDate = document.getElementById('endDate');
    const startHour = document.getElementById('startHour');
    const endHour = document.getElementById('endHour');
    if (startDate && !startDate.value) startDate.value = today;
    if (endDate && !endDate.value) endDate.value = today;
    if (startHour) startHour.value = '00';
    if (endHour) endHour.value = '06';
}

async function fetchJsonOrError(response) {
    const contentType = response.headers.get('content-type') || '';
    if (contentType.includes('application/json')) {
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `请求失败 (${response.status})`);
        return data;
    }
    const text = await response.text();
    const preview = text.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 160);
    throw new Error(preview ? `服务器返回非 JSON 响应 (${response.status}): ${preview}` : `服务器返回非 JSON 响应 (${response.status})`);
}

// ==================== 浏览模式：可视化 ====================
function showVizEmpty(message) {
    const empty = document.getElementById('vizEmpty');
    const mapEl = document.getElementById('vizMap');
    const legend = document.getElementById('vizLegend');
    if (empty) {
        empty.innerHTML = message || '暂无可视化数据<br><small>请先提交任务或放置 wrfout 文件</small>';
        empty.style.display = 'block';
    }
    if (mapEl) mapEl.style.display = 'none';
    if (legend) legend.style.display = 'none';
    document.getElementById('headerInfo').textContent = '';
    document.getElementById('vizTimeLabel').textContent = '';
    const stats = document.getElementById('vizStatsPanel');
    if (stats) { stats.classList.remove('active'); stats.innerHTML = ''; }
}
function showVizMap() {
    const empty = document.getElementById('vizEmpty');
    const mapEl = document.getElementById('vizMap');
    const legend = document.getElementById('vizLegend');
    if (empty) empty.style.display = 'none';
    if (mapEl) mapEl.style.display = 'block';
    if (legend) legend.style.display = 'block';
}
async function loadVizById(vizId) {
    if (!vizId) throw new Error('缺少可视化结果 ID');
    window.currentVizId = vizId;
    const meta = await fetch('/api/viz-data/'+encodeURIComponent(vizId)+'/meta').then(fetchJsonOrError);
    vizMeta=meta;
    vizCurrentDomain = meta.default_domain || (meta.available_domains||[]).slice(-1)[0] || '';
    vizDomainData = {};
    await loadVizDomains(vizId, [vizCurrentDomain]);
    rebuildVizData([vizCurrentDomain]);
    vizCurrentVar=meta.default_var||Object.keys(vizVarData)[0]; vizCurrentTime=0;
    showVizMap();
    updateVizHeader();
    const stats = document.getElementById('vizStatsPanel');
    if (stats) { stats.classList.remove('active'); stats.innerHTML = ''; }
    initVizMap();
}
async function reloadVizDomain() {
    if (!vizMeta || !vizMeta.file_name && !window.currentVizId) return;
    const vizId = window.currentVizId;
    const domain = document.getElementById('vizDomainSelect').value;
    const domains = vizMeta.available_domains || (vizMeta.domains || []).map(d=>d.id) || ['d01'];
    const requestedDomains = domain === 'all' ? domains : [domain];
    const results = await Promise.allSettled(requestedDomains.map(d => loadVizDomainData(vizId, d)));
    const loadedDomains = requestedDomains.filter((d, i) => results[i].status === 'fulfilled');
    if (!loadedDomains.length) throw new Error('未能加载所选嵌套层的数据');
    if (loadedDomains.length !== requestedDomains.length) {
        console.warn('部分嵌套层数据不可用', results);
    }
    vizCurrentDomain = domain;
    rebuildVizData(loadedDomains);
    vizCurrentVar = vizVarData[vizCurrentVar] ? vizCurrentVar : (vizMeta.default_var && vizVarData[vizMeta.default_var] ? vizMeta.default_var : Object.keys(vizVarData)[0]);
    vizCurrentTime = 0;
    updateVizHeader();
    populateVizControls(); drawVizGrids(); drawVizDomainBounds(); updateVizLegend(); fitVizView();
}
async function loadVizDomainData(vizId, domain) {
    if (vizDomainData[domain]) return vizDomainData[domain];
    const qs = '?domain='+encodeURIComponent(domain);
    const [polygons, variables, meta] = await Promise.all([
        fetch('/api/viz-data/'+encodeURIComponent(vizId)+'/polygons'+qs).then(fetchJsonOrError),
        fetch('/api/viz-data/'+encodeURIComponent(vizId)+'/variables'+qs).then(fetchJsonOrError),
        fetch('/api/viz-data/'+encodeURIComponent(vizId)+'/meta'+qs).then(fetchJsonOrError),
    ]);
    vizDomainData[domain] = {polygons, variables, meta};
    return vizDomainData[domain];
}
async function loadVizDomains(vizId, domains) {
    await Promise.all(domains.filter(Boolean).map(domain => loadVizDomainData(vizId, domain)));
}
function rebuildVizData(domains) {
    vizVisibleDomains = domains.filter(domain => vizDomainData[domain]);
    const dataSets = vizVisibleDomains.map(domain => vizDomainData[domain]);
    if (!dataSets.length) { vizGridData=[]; vizVarData={}; vizTimeLabels=[]; return; }
    const variableNames = Object.keys(dataSets[0].variables).filter(key => dataSets.every(data => data.variables[key]));
    const baseTimes = dataSets[0].meta.time_labels || vizMeta.time_labels || [];
    vizTimeLabels = baseTimes.filter(label => dataSets.every(data => (data.meta.time_labels || vizMeta.time_labels || []).includes(label)));
    if (!vizTimeLabels.length) vizTimeLabels = baseTimes;
    vizGridData = [];
    vizVisibleDomains.forEach(domain => {
        vizDomainData[domain].polygons.forEach(grid => vizGridData.push({...grid, domain}));
    });
    vizVarData = {};
    variableNames.forEach(key => {
        const base = dataSets[0].variables[key];
        const allTimesValues = vizTimeLabels.map(label => {
            const values = [];
            vizVisibleDomains.forEach(domain => {
                const data = vizDomainData[domain];
                const labels = data.meta.time_labels || vizMeta.time_labels || [];
                const index = labels.indexOf(label);
                const row = data.variables[key].all_times_values[index];
                if (row) values.push(...row);
            });
            return values;
        });
        const allValues = allTimesValues.flat();
        if (!allValues.length) return;
        vizVarData[key] = {...base, all_times_values:allTimesValues, num_times:vizTimeLabels.length,
            min:Math.min(...allValues), max:Math.max(...allValues)};
    });
}
function updateVizHeader() {
    const label = vizCurrentDomain === 'all' ? `全部层 ${vizVisibleDomains.map(d=>d.toUpperCase()).join('/')}` : (vizCurrentDomain || '单层').toUpperCase();
    document.getElementById('headerInfo').textContent=`${vizMeta.file_name||window.currentVizId} | ${label} | ${vizGridData.length} 网格 | ${vizTimeLabels.length} 时间步`;
}
async function loadDefaultViz(historyItems) {
    try {
        await loadVizById('default');
    } catch(e) {
        const first = (historyItems || []).find(item => item.has_viz && (item.sig || item.dir_name));
        if (first) {
            try {
                await loadVizById(first.sig || first.dir_name);
                return;
            } catch(inner) {
                console.error(inner);
            }
        }
        showVizEmpty('暂无可视化数据<br><small>请先提交任务或放置 wrfout 文件</small>');
    }
}
function initVizMap() {
    if (vizMap) { vizMap.remove(); vizMap=null; }
    vizMap = L.map('vizMap', {zoomControl:true}).setView([vizMeta.center[1]||32, vizMeta.center[0]||119], (vizMeta.center?8:5));
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom:18, attribution:'&copy; OpenStreetMap'}).addTo(vizMap);
    populateVizControls(); drawVizGrids(); drawVizDomainBounds(); updateVizLegend();
}
function populateVizControls() {
    const ds = document.getElementById('vizDomainSelect');
    const domains = vizMeta.available_domains || (vizMeta.domains || []).map(d=>d.id) || [];
    const domainOptions = domains.length ? domains : ['d01'];
    ds.style.display = 'inline-block';
    const selected = vizCurrentDomain || ds.value || vizMeta.default_domain || domainOptions[domainOptions.length-1];
    ds.innerHTML = domainOptions.map(d=>`<option value="${d}" ${d===selected?'selected':''}>${d.toUpperCase()}</option>`).join('') + (domainOptions.length > 1 ? `<option value="all" ${selected==='all'?'selected':''}>全部层</option>` : '');
    const vs = document.getElementById('vizVarSelect');
    vs.innerHTML = Object.entries(vizVarData).map(([k,v])=>`<option value="${k}" ${k===vizCurrentVar?'selected':''}>${k} (${v.units})</option>`).join('');
    const ts = document.getElementById('vizTimeSelect'), ab = document.getElementById('vizAnimateBtn');
    if (vizTimeLabels.length > 1) {
        ts.style.display='inline-block'; ab.style.display='inline-block';
        ts.innerHTML = vizTimeLabels.map((t,i)=>`<option value="${i}">${t}</option>`).join('');
        document.getElementById('vizTimeLabel').textContent = '时间: '+(vizTimeLabels[0]||'-');
    } else {
        ts.style.display='none'; ab.style.display='none';
        document.getElementById('vizTimeLabel').textContent = vizTimeLabels[0] ? '时间: '+vizTimeLabels[0] : '';
    }
}
function onVizDomainChange() { reloadVizDomain().catch(e=>alert(e.message)); }
function getVizColor(value, vkey) {
    const info = vizVarData[vkey]; if(!info||info.min===info.max) return '#808080';
    const norm = Math.max(0,Math.min(1,(value-info.min)/(info.max-info.min)));
    const colors = [{colors:['#313695','#4575b4','#74add1','#abd9e9','#e0f3f8','#ffffbf','#fee090','#fdae61','#f46d43','#d73027']}][0].colors;
    const idx = norm*(colors.length-1), iL=Math.floor(idx), iH=Math.ceil(idx);
    if(iL===iH) return colors[iL];
    const f=idx-iL, c1=colors[iL], c2=colors[iH];
    const r1=parseInt(c1.slice(1,3),16),g1=parseInt(c1.slice(3,5),16),b1=parseInt(c1.slice(5,7),16);
    const r2=parseInt(c2.slice(1,3),16),g2=parseInt(c2.slice(3,5),16),b2=parseInt(c2.slice(5,7),16);
    return '#'+[Math.round(r1+(r2-r1)*f),Math.round(g1+(g2-g1)*f),Math.round(b1+(b2-b1)*f)].map(v=>v.toString(16).padStart(2,'0')).join('');
}
function drawVizGrids() {
    vizOverlays.forEach(o=>vizMap.removeLayer(o)); vizOverlays=[];
    const vals = vizVarData[vizCurrentVar].all_times_values[vizCurrentTime]; if(!vals) return;
    vizGridData.forEach((g,i)=>{
        const c = getVizColor(vals[i], vizCurrentVar);
        const poly = L.polygon(g.points.map(p=>[p[1],p[0]]), {color:c,weight:1,opacity:.8,fillColor:c,fillOpacity:.6});
        poly.bindPopup(`<b>${g.domain.toUpperCase()} ${vizCurrentVar}</b>: ${vals[i].toFixed(2)} ${vizVarData[vizCurrentVar].units}<br>位置: ${g.center_lat.toFixed(2)}°N, ${g.center_lon.toFixed(2)}°E`);
        poly.addTo(vizMap); vizOverlays.push(poly);
    });
}
function drawVizDomainBounds() {
    if (!vizMap) return;
    vizBoundaryOverlays.forEach(o=>vizMap.removeLayer(o)); vizBoundaryOverlays=[];
    const domains = vizMeta.domains || [];
    const selected = document.getElementById('vizDomainSelect')?.value || vizCurrentDomain;
    domains.forEach((d, idx)=>{
        if (!d.bounds || !d.bounds.length) return;
        if (selected !== 'all' && d.id !== vizCurrentDomain) {
            // 单层模式仍保留其他层边界，但降低透明度，帮助识别嵌套关系。
        }
        const color = DOMAIN_COLORS[idx % DOMAIN_COLORS.length];
        const opacity = (selected === 'all' || d.id === vizCurrentDomain) ? 0.95 : 0.35;
        const poly = L.polygon(d.bounds.map(p=>[p[1],p[0]]), {color,weight:2,opacity,fill:false,dashArray:(selected === 'all' || d.id===vizCurrentDomain)?'':'6 4'});
        poly.bindTooltip(d.label || d.id.toUpperCase(), {permanent:false});
        poly.addTo(vizMap); vizBoundaryOverlays.push(poly);
    });
}
function refreshVisibleVizStats() {
    const panel = document.getElementById('vizStatsPanel');
    if (panel && panel.classList.contains('active')) renderVizStats();
}
function onVizVarChange() { vizCurrentVar=document.getElementById('vizVarSelect').value; updateVizLegend(); if(vizOverlays.length) drawVizGrids(); refreshVisibleVizStats(); }
function onVizTimeChange() { vizCurrentTime=parseInt(document.getElementById('vizTimeSelect').value); document.getElementById('vizTimeLabel').textContent='时间: '+vizTimeLabels[vizCurrentTime]; if(vizOverlays.length) drawVizGrids(); refreshVisibleVizStats(); }
function toggleVizGrids() { if(vizOverlays.length){vizOverlays.forEach(o=>vizMap.removeLayer(o));vizOverlays=[];}else drawVizGrids(); }
function toggleVizAnimate() {
    const btn=document.getElementById('vizAnimateBtn');
    if(vizAnimTimer){clearInterval(vizAnimTimer);vizAnimTimer=null;btn.textContent='▶ 播放';return;}
    btn.textContent='⏸ 停止';
    vizAnimTimer=setInterval(()=>{vizCurrentTime=(vizCurrentTime+1)%vizVarData[vizCurrentVar].num_times;document.getElementById('vizTimeSelect').value=vizCurrentTime;document.getElementById('vizTimeLabel').textContent='时间: '+vizTimeLabels[vizCurrentTime];if(vizOverlays.length)drawVizGrids();refreshVisibleVizStats();},1000);
}
function showVizStats() {
    renderVizStats();
    const panel = document.getElementById('vizStatsPanel');
    if (panel) panel.classList.add('active');
}
function renderVizStats() {
    if (!vizVarData || !vizVarData[vizCurrentVar]) return;
    const vals=vizVarData[vizCurrentVar].all_times_values[vizCurrentTime];
    if (!vals || !vals.length) return;
    const mn=Math.min(...vals),mx=Math.max(...vals),avg=vals.reduce((a,b)=>a+b)/vals.length;
    const units = vizVarData[vizCurrentVar].units || '';
    const timeLabel = vizTimeLabels[vizCurrentTime] || '-';
    const panel = document.getElementById('vizStatsPanel');
    if (!panel) return;
    panel.innerHTML = `<strong>${vizCurrentVar}</strong> 时间: ${timeLabel}　最小值: ${mn.toFixed(2)} ${units}　最大值: ${mx.toFixed(2)} ${units}　平均值: ${avg.toFixed(2)} ${units}`;
}
function fitVizView() {
    const pts=[]; vizGridData.forEach(g=>g.points.forEach(p=>pts.push([p[1],p[0]])));
    if(pts.length) vizMap.fitBounds(pts);
}
function updateVizLegend() {
    const info=vizVarData[vizCurrentVar]; if(!info) return;
    document.getElementById('vizLegendTitle').textContent=`${vizCurrentVar} (${info.units})`;
    document.getElementById('vizColorBar').style.background=`linear-gradient(to right, #313695, #4575b4, #74add1, #abd9e9, #e0f3f8, #ffffbf, #fee090, #fdae61, #f46d43, #d73027)`;
    document.getElementById('vizLegendValues').textContent=`${info.min.toFixed(2)} ~ ${info.max.toFixed(2)}`;
}

// ==================== 配置模式：地图 + 域名 ====================
async function initPickMap() {
    if (typeof L === 'undefined') { document.getElementById('pickMap').innerHTML='地图加载失败'; return; }
    const lat=parseFloat(document.getElementById('refLat').value)||32.048, lng=parseFloat(document.getElementById('refLon').value)||118.825;
    pickMap = L.map('pickMap', {zoomControl:true}).setView([lat,lng],8);
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom:18, attribution:'&copy; OpenStreetMap'}).addTo(pickMap);
    pickMarker = L.marker([lat,lng], {draggable:true}).addTo(pickMap);
    // 地图点击
    pickMap.on('click', e => { updateCenter(e.latlng.lng, e.latlng.lat); });
    pickMarker.on('dragend', () => { const p=pickMarker.getLatLng(); updateCenter(p.lng, p.lat); });
    // 鼠标拖拽框选
    pickMap.on('mousedown', e => {
        if (e.originalEvent.shiftKey) return; // Shift+click = normal pan
        drawStart = [e.latlng.lat, e.latlng.lng];
        if (drawingRect) pickMap.removeLayer(drawingRect);
        drawingRect = L.rectangle([drawStart, drawStart], {color:'#ff9800',weight:2,dashArray:'5 5',fillOpacity:0.1}).addTo(pickMap);
        pickMap.dragging.disable();
        pickMap.on('mousemove', onDrawMove);
        pickMap.on('mouseup', onDrawEnd);
    });
    document.getElementById('refLat').addEventListener('change', ()=>{const l=parseFloat(document.getElementById('refLat').value)||32;const ln=parseFloat(document.getElementById('refLon').value)||119;pickMarker.setLatLng([l,ln]);pickMap.setView([l,ln],pickMap.getZoom());drawAllDomainRects();});
    document.getElementById('refLon').addEventListener('change', ()=>{const l=parseFloat(document.getElementById('refLat').value)||32;const ln=parseFloat(document.getElementById('refLon').value)||119;pickMarker.setLatLng([l,ln]);pickMap.setView([l,ln],pickMap.getZoom());drawAllDomainRects();});
    recomputeAllDomains(); updateDomainUI(); drawAllDomainRects();
}
function onDrawMove(e) {
    if (!drawStart || !drawingRect) return;
    drawingRect.setBounds([drawStart, [e.latlng.lat, e.latlng.lng]]);
}
function onDrawEnd(e) {
    pickMap.dragging.enable();
    pickMap.off('mousemove', onDrawMove);
    pickMap.off('mouseup', onDrawEnd);
    if (!drawStart || !drawingRect) return;
    const bounds = drawingRect.getBounds();
    const center = bounds.getCenter();
    const level = getActiveDomainLevel();
    const parentBounds = level > 1 ? domainBounds(level - 2) : null;
    if (parentBounds && !parentBounds.contains(bounds.getSouthWest()) || parentBounds && !parentBounds.contains(bounds.getNorthEast())) {
        alert(`D0${level} 必须完全位于 D0${level-1} 范围内`);
        pickMap.removeLayer(drawingRect); drawingRect = null; drawStart = null;
        drawAllDomainRects();
        return;
    }
    if (level === 1) updateCenter(center.lng, center.lat, false);
    ensureDomainStateFromInputs();
    const d = domainConfigs[level-1];
    const cosLat=Math.cos(center.lat*Math.PI/180);
    const widthM = Math.abs(bounds.getEast() - bounds.getWest()) * METERS_PER_DEG * cosLat;
    const heightM = Math.abs(bounds.getNorth() - bounds.getSouth()) * METERS_PER_DEG;
    d.e_we = Math.max(10, Math.floor(widthM / d.dx) + 1);
    d.e_sn = Math.max(10, Math.floor(heightM / d.dx) + 1);
    if (level > 1) {
        d.e_we = normalizeNestedGrid(d.e_we, d.grid_ratio);
        d.e_sn = normalizeNestedGrid(d.e_sn, d.grid_ratio);
    }
    d.centerLat = center.lat;
    d.centerLng = center.lng;
    if (level > 1) updateChildParentStartFromCenter(level);
    syncDomainInputs();
    pickMap.removeLayer(drawingRect); drawingRect = null; drawStart = null;
    updateDomainUI(); drawAllDomainRects();
}
function updateCenter(lng, lat, redraw=true) {
    document.getElementById('refLat').value = lat.toFixed(3);
    document.getElementById('refLon').value = lng.toFixed(3);
    document.getElementById('mapLat').textContent = lat.toFixed(3);
    document.getElementById('mapLng').textContent = lng.toFixed(3);
    pickMarker.setLatLng([lat, lng]);
    if (domainConfigs[0]) { domainConfigs[0].centerLat = lat; domainConfigs[0].centerLng = lng; }
    if (redraw) drawAllDomainRects();
}

// ==================== 域名计算 (outside-in) ====================
function computeChildGrid(pEWe, pESn, ratio, pad) {
    pad = pad || 8;
    const iEW = pEWe - 2*pad, iSN = pESn - 2*pad;
    const cEWm1 = Math.floor(iEW/ratio)*ratio, cSNm1 = Math.floor(iSN/ratio)*ratio;
    return {e_we:cEWm1+1, e_sn:cSNm1+1, iPS:pad+1+Math.floor((iEW-cEWm1)/2), jPS:pad+1+Math.floor((iSN-cSNm1)/2)};
}
function normalizeNestedGrid(value, ratio) {
    value = Math.max(10, parseInt(value) || 10);
    ratio = Math.max(1, parseInt(ratio) || 1);
    if (ratio <= 1) return value;
    const lower = Math.max(10, Math.floor((value - 1) / ratio) * ratio + 1);
    const upper = Math.max(10, Math.ceil((value - 1) / ratio) * ratio + 1);
    return (value - lower) <= (upper - value) ? lower : upper;
}
function getActiveDomainLevel() {
    return Math.max(1, Math.min(getDomainCount(), parseInt(document.getElementById('activeDomainLevel')?.value || 1)));
}
function ensureDomainStateFromInputs() {
    const lat=parseFloat(document.getElementById('refLat').value)||32.048, lng=parseFloat(document.getElementById('refLon').value)||118.825;
    const count = getDomainCount();
    const next = [];
    for (let i=1; i<=count; i++) {
        const prev = domainConfigs[i-1] || {};
        const parent = next[i-2];
        const dx = parseInt(document.querySelector(`.domain-dx-sel[data-level="${i}"]`)?.value || (parent ? Math.round(parent.dx/3) : 27000));
        const ratio = parent && dx ? Math.round(parent.dx/dx) : 1;
        let e_we = Math.max(10, parseInt(document.getElementById('ewe_'+i)?.value || prev.e_we || (i===1 ? 100 : 61)));
        let e_sn = Math.max(10, parseInt(document.getElementById('esn_'+i)?.value || prev.e_sn || (i===1 ? 80 : 49)));
        if (i > 1) {
            e_we = normalizeNestedGrid(e_we, ratio);
            e_sn = normalizeNestedGrid(e_sn, ratio);
        }
        const iStart = i===1 ? 1 : Math.max(1, parseInt(document.getElementById('ips_'+i)?.value || prev.i_parent_start || 6));
        const jStart = i===1 ? 1 : Math.max(1, parseInt(document.getElementById('jps_'+i)?.value || prev.j_parent_start || 6));
        next.push({dx, dy:dx, e_we, e_sn, grid_ratio:ratio, i_parent_start:iStart, j_parent_start:jStart, centerLat:prev.centerLat, centerLng:prev.centerLng});
    }
    next[0].centerLat = lat;
    next[0].centerLng = lng;
    domainConfigs = next;
    for (let i=2; i<=count; i++) updateChildCenterFromParentStart(i);
}
function recomputeAllDomains() {
    ensureDomainStateFromInputs();
}
function getDomainCount() { return document.querySelectorAll('.domain-config-row').length; }
function onPerDomainChange() { ensureDomainStateFromInputs(); syncDomainInputs(); updateDomainUI(); drawAllDomainRects(); }
function onDomainInputChange() { ensureDomainStateFromInputs(); syncDomainInputs(); updateDomainUI(); drawAllDomainRects(); }
function addNestedDomain() {
    const count = getDomainCount(); if (count>=4) return;
    ensureDomainStateFromInputs();
    const newLvl = count+1, color = DOMAIN_COLORS[newLvl-1];
    const parentDx = domainConfigs[count-1].dx, childDx = parentDx/3;
    const opts = (newLvl===2?{9000:'9km',5000:'5km',3000:'3km',2000:'2km'}:newLvl===3?{3000:'3km',2000:'2km',1000:'1km'}:{2000:'2km',1000:'1km'});
    const optsH = Object.entries(opts).map(([v,l])=>`<option value="${v}" ${parseInt(v)===Math.round(childDx)?'selected':''}>${l}</option>`).join('');
    const child = computeChildGrid(domainConfigs[count-1].e_we, domainConfigs[count-1].e_sn, Math.round(parentDx/childDx), Math.max(4, 10-(newLvl-2)*3));
    const row = document.createElement('div');
    row.className='domain-config-row'; row.id='domainRow_'+newLvl;
    row.innerHTML = `<span class="domain-tag" style="background:${color};">D0${newLvl}</span>
        <label style="font-size:12px;">分辨率</label><select class="domain-dx-sel" data-level="${newLvl}" onchange="onPerDomainChange()">${optsH}</select>
        <label style="font-size:12px;">e_we</label><input type="number" class="domain-num-input domain-e-sel" id="ewe_${newLvl}" value="${child.e_we}" min="10" max="500" onchange="onDomainInputChange()">
        <label style="font-size:12px;">e_sn</label><input type="number" class="domain-num-input domain-e-sel" id="esn_${newLvl}" value="${child.e_sn}" min="10" max="500" onchange="onDomainInputChange()">
        <label style="font-size:12px;">i_parent_start</label><input type="number" class="domain-num-input" id="ips_${newLvl}" value="${child.iPS}" min="1" onchange="onDomainInputChange()">
        <label style="font-size:12px;">j_parent_start</label><input type="number" class="domain-num-input" id="jps_${newLvl}" value="${child.jPS}" min="1" onchange="onDomainInputChange()">
        <span class="domain-grid-info" id="d0${newLvl}Coverage" style="font-size:11px;color:#999;margin-left:auto;"></span>
        <button type="button" onclick="removeNestedDomain(${newLvl})" style="border:none;background:none;color:#e53935;cursor:pointer;font-size:16px;padding:0 4px;">×</button>`;
    document.getElementById('domainConfigs').appendChild(row);
    const activeSel = document.getElementById('activeDomainLevel');
    if (activeSel) {
        activeSel.insertAdjacentHTML('beforeend', `<option value="${newLvl}">D0${newLvl}</option>`);
        activeSel.value = String(newLvl);
    }
    recomputeAllDomains(); updateDomainUI(); drawAllDomainRects();
}
function removeNestedDomain(level) {
    const row = document.getElementById('domainRow_'+level); if(row) row.remove();
    document.querySelectorAll('.domain-config-row').forEach((r,i)=>{
        const lvl=i+1; r.id='domainRow_'+lvl;
        const tag=r.querySelector('.domain-tag'); if(tag){tag.textContent='D0'+lvl;tag.style.background=DOMAIN_COLORS[lvl-1];}
        const sel=r.querySelector('.domain-dx-sel'); if(sel) sel.setAttribute('data-level',lvl);
        const cov=r.querySelector('[id$="Coverage"]'); if(cov) cov.id='d0'+lvl+'Coverage';
    });
    const activeSel = document.getElementById('activeDomainLevel');
    if (activeSel) {
        activeSel.innerHTML = Array.from({length:getDomainCount()}, (_,i)=>`<option value="${i+1}">D0${i+1}</option>`).join('');
        activeSel.value = String(Math.min(level, getDomainCount()));
    }
    recomputeAllDomains(); updateDomainUI(); drawAllDomainRects();
}
function syncDomainInputs() {
    domainConfigs.forEach((d,i)=>{
        const lvl=i+1;
        const ewe=document.getElementById('ewe_'+lvl), esn=document.getElementById('esn_'+lvl);
        if(ewe) ewe.value=d.e_we;
        if(esn) esn.value=d.e_sn;
        const ips=document.getElementById('ips_'+lvl), jps=document.getElementById('jps_'+lvl);
        if(ips) ips.value=d.i_parent_start;
        if(jps) jps.value=d.j_parent_start;
    });
}
function updateDomainUI() {
    domainConfigs.forEach((d,i)=>{
        const cov=document.getElementById('d0'+(i+1)+'Coverage');
        if(cov) cov.textContent = `${d.e_we}×${d.e_sn} ≈${((d.e_we-1)*d.dx/1000).toFixed(0)}×${((d.e_sn-1)*d.dx/1000).toFixed(0)}km`;
    });
    const ts = 5*(domainConfigs[0].dx/1000);
    document.getElementById('cflInfo').innerHTML=`<span class="cfl-ok">✓ CFL: time_step=${ts}s (5×${domainConfigs[0].dx/1000}km)</span>`;
}
function domainBounds(idx) {
    const d = domainConfigs[idx];
    if (!d) return null;
    const lat = d.centerLat ?? (parseFloat(document.getElementById('refLat').value)||32.048);
    const lng = d.centerLng ?? (parseFloat(document.getElementById('refLon').value)||118.825);
    const cosLat=Math.cos(lat*Math.PI/180);
    const hEW=(d.e_we-1)*d.dx/2, hNS=(d.e_sn-1)*d.dx/2;
    const dLng=hEW/(METERS_PER_DEG*cosLat), dLat=hNS/METERS_PER_DEG;
    return L.latLngBounds([[lat-dLat,lng-dLng],[lat+dLat,lng+dLng]]);
}
function updateChildCenterFromParentStart(level) {
    const child = domainConfigs[level-1], parent = domainConfigs[level-2];
    if (!child || !parent) return;
    const pLat = parent.centerLat ?? (parseFloat(document.getElementById('refLat').value)||32.048);
    const pLng = parent.centerLng ?? (parseFloat(document.getElementById('refLon').value)||118.825);
    const pCos=Math.cos(pLat*Math.PI/180);
    const parentWest = pLng - (((parent.e_we-1)*parent.dx/2)/(METERS_PER_DEG*pCos));
    const parentSouth = pLat - (((parent.e_sn-1)*parent.dx/2)/METERS_PER_DEG);
    const childWidthParent = (child.e_we - 1) / child.grid_ratio;
    const childHeightParent = (child.e_sn - 1) / child.grid_ratio;
    const centerI = (child.i_parent_start - 1) + childWidthParent / 2;
    const centerJ = (child.j_parent_start - 1) + childHeightParent / 2;
    child.centerLng = parentWest + (centerI * parent.dx) / (METERS_PER_DEG*pCos);
    child.centerLat = parentSouth + (centerJ * parent.dx) / METERS_PER_DEG;
}
function updateChildParentStartFromCenter(level) {
    const child = domainConfigs[level-1], parent = domainConfigs[level-2];
    if (!child || !parent) return;
    const pLat = parent.centerLat ?? (parseFloat(document.getElementById('refLat').value)||32.048);
    const pLng = parent.centerLng ?? (parseFloat(document.getElementById('refLon').value)||118.825);
    const pCos=Math.cos(pLat*Math.PI/180);
    const parentWest = pLng - (((parent.e_we-1)*parent.dx/2)/(METERS_PER_DEG*pCos));
    const parentSouth = pLat - (((parent.e_sn-1)*parent.dx/2)/METERS_PER_DEG);
    const childWidthParent = (child.e_we - 1) / child.grid_ratio;
    const childHeightParent = (child.e_sn - 1) / child.grid_ratio;
    const centerI = ((child.centerLng - parentWest) * METERS_PER_DEG*pCos) / parent.dx;
    const centerJ = ((child.centerLat - parentSouth) * METERS_PER_DEG) / parent.dx;
    child.i_parent_start = Math.max(1, Math.round(centerI - childWidthParent / 2) + 1);
    child.j_parent_start = Math.max(1, Math.round(centerJ - childHeightParent / 2) + 1);
}
function drawAllDomainRects() {
    if (!pickMap) return;
    ensureDomainStateFromInputs();
    const activeLevel = getActiveDomainLevel();
    DOMAIN_OVERLAYS.splice(0).forEach(o=>pickMap.removeLayer(o));
    domainConfigs.forEach((d,i)=>{
        const b = domainBounds(i);
        if (!b) return;
        const sw=b.getSouthWest(), ne=b.getNorthEast();
        const poly = L.polygon([[sw.lat,sw.lng],[sw.lat,ne.lng],[ne.lat,ne.lng],[ne.lat,sw.lng]], {
            color:DOMAIN_COLORS[i], weight:(i+1)===activeLevel?4:(i===0?3:2), opacity:.9, fillColor:DOMAIN_COLORS[i], fillOpacity:.06, dashArray:(i+1)===activeLevel?'':'6 6'
        }).addTo(pickMap);
        poly.bindTooltip(`D0${i+1}`, {permanent:false});
        DOMAIN_OVERLAYS.push(poly);
    });
}

// ==================== 物理方案 ====================
function initExpertPanel() {
    ['mp_physics','cu_physics','ra_lw_physics','ra_sw_physics','bl_pbl_physics','sf_sfclay_physics','sf_surface_physics','sf_urban_physics','num_soil_layers','num_land_cat','radt'].forEach(k=>{
        const sel=document.getElementById(k); if(!sel||!PHYSICS_OPTIONS_JS[k]) return;
        sel.innerHTML=Object.entries(PHYSICS_OPTIONS_JS[k]).map(([v,l])=>`<option value="${v}">${v} - ${l}</option>`).join('');
    });
    onPresetChange();
}
function onPresetChange() {
    const preset=document.getElementById('physicsPreset').value;
    const vals=PHYSICS_PRESETS_JS[preset]; if(!vals) return;
    Object.entries(vals).forEach(([k,v])=>{const sel=document.getElementById(k);if(sel)sel.value=v;});
    validateCompat();
}
function toggleExpertPanel() {
    expertExpanded=!expertExpanded;
    document.getElementById('expertPanel').style.display=expertExpanded?'block':'none';
    document.getElementById('expertToggle').textContent=expertExpanded?'收起专家面板 ▾':'展开专家面板 ▸';
}
function onExpertChange() { document.getElementById('physicsPreset').value=''; validateCompat(); }
function validateCompat() {
    const warn=document.getElementById('compatWarning');
    const warns=[];
    document.querySelectorAll('.param-incompat').forEach(e=>e.classList.remove('param-incompat'));
    COMPAT_RULES_JS.forEach(([cf,cv,rf,al])=>{
        const ce=document.getElementById(cf), re=document.getElementById(rf);
        if(ce&&re&&parseInt(ce.value)===cv&&!al.includes(parseInt(re.value))) {
            const fg=document.getElementById('fg_'+rf); if(fg)fg.classList.add('param-incompat');
            warns.push(`${cf}=${cv} → ${rf}=${al.join('/')}`);
        }
    });
    if(warns.length>0){warn.textContent='⚠️ 兼容性警告: '+warns.join('; ');warn.classList.add('show');}
    else warn.classList.remove('show');
}
function onDataSourceChange() {
    document.getElementById('num_metgrid_levels').value = document.getElementById('dataSource').value==='gfs'?'34':'38';
    // GFS 推荐 D01=27km
    if(document.getElementById('dataSource').value==='gfs') {
        document.querySelector('.domain-dx-sel[data-level="1"]').value='27000';
        onPerDomainChange();
    }
}
function onExecutionModeChange() {
    const local = document.getElementById('executionMode').value === 'local';
    const source = document.getElementById('dataSource');
    if (local) source.value = 'gfs';
    source.disabled = local;
    onDataSourceChange();
}

async function restoreRetryTask() {
    const taskId = new URLSearchParams(window.location.search).get('retry_task');
    if (!taskId) return;
    const notice = document.getElementById('retryNotice');
    try {
        const task = await fetch('/api/tasks/' + encodeURIComponent(taskId)).then(fetchJsonOrError);
        const p = task.params || {};
        if (!Object.keys(p).length) throw new Error('任务参数不可用');
        const pad = n => String(n).padStart(2, '0');
        document.getElementById('startDate').value = `${p.start_year}-${pad(p.start_month)}-${pad(p.start_day)}`;
        document.getElementById('endDate').value = `${p.end_year}-${pad(p.end_month)}-${pad(p.end_day)}`;
        document.getElementById('startHour').value = pad(p.start_hour);
        document.getElementById('endHour').value = pad(p.end_hour);
        document.getElementById('refLat').value = p.ref_lat;
        document.getElementById('refLon').value = p.ref_lon;
        document.getElementById('executionMode').value = p.execution_mode || 'local';
        onExecutionModeChange();
        document.getElementById('dataSource').value = p.data_source || (p.execution_mode === 'hpc' ? 'era5' : 'gfs');
        onDataSourceChange();
        document.getElementById('gfsFileIntervalHours').value = p.gfs_file_interval_hours || 6;
        document.getElementById('assimilationScheme').value = p.assimilation_scheme || 'off';

        const maxDom = Math.max(1, Math.min(4, Number(p.max_dom) || 1));
        while (getDomainCount() < maxDom) addNestedDomain();
        while (getDomainCount() > maxDom) removeNestedDomain(getDomainCount());
        domainConfigs = Array.from({length:maxDom}, (_, index) => {
            const level = index + 1;
            const prior = domainConfigs[index] || {};
            return {
                dx: Number(p[`dx_d0${level}`]) || prior.dx,
                dy: Number(p[`dy_d0${level}`]) || Number(p[`dx_d0${level}`]) || prior.dx,
                e_we: Number(p[`e_we_d0${level}`]) || prior.e_we,
                e_sn: Number(p[`e_sn_d0${level}`]) || prior.e_sn,
                grid_ratio: Number(p[`grid_ratio_d0${level}`]) || prior.grid_ratio || 1,
                i_parent_start: level === 1 ? 1 : (Number(p[`i_parent_start_d0${level}`]) || prior.i_parent_start || 6),
                j_parent_start: level === 1 ? 1 : (Number(p[`j_parent_start_d0${level}`]) || prior.j_parent_start || 6),
                centerLat: level === 1 ? Number(p.ref_lat) : prior.centerLat,
                centerLng: level === 1 ? Number(p.ref_lon) : prior.centerLng,
            };
        });
        domainConfigs.forEach((domain, index) => {
            const select = document.querySelector(`.domain-dx-sel[data-level="${index + 1}"]`);
            if (select) select.value = String(domain.dx);
        });
        syncDomainInputs();
        for (let level = 2; level <= maxDom; level++) updateChildCenterFromParentStart(level);
        updateDomainUI(); drawAllDomainRects();

        ['mp_physics','cu_physics','ra_lw_physics','ra_sw_physics','bl_pbl_physics','sf_sfclay_physics','sf_surface_physics','sf_urban_physics','num_soil_layers','num_land_cat','radt','num_metgrid_levels'].forEach(key => {
            const element = document.getElementById(key);
            if (element && p[key] !== undefined) element.value = String(p[key]);
        });
        document.getElementById('physicsPreset').value = p.physics_preset || '';
        validateCompat();
        notice.textContent = `已恢复任务 ${task.display_id || taskId} 的参数，请检查后重新提交。`;
        notice.style.display = 'inline';
    } catch (error) {
        notice.textContent = `无法恢复原任务参数：${error.message}；已保留默认配置。`;
        notice.style.display = 'inline';
    }
}

// ==================== 提交任务 ====================
function validateForm() {
    const lat=parseFloat(document.getElementById('refLat').value), lon=parseFloat(document.getElementById('refLon').value);
    if(isNaN(lat)||lat<-90||lat>90) { alert('纬度无效'); return false; }
    if(isNaN(lon)||lon<-180||lon>180) { alert('经度无效'); return false; }
    const sd=new Date(document.getElementById('startDate').value+'T'+(document.getElementById('startHour').value||'00')+':00:00');
    const ed=new Date(document.getElementById('endDate').value+'T'+(document.getElementById('endHour').value||'00')+':00:00');
    if(isNaN(sd.getTime())||isNaN(ed.getTime())) { alert('日期无效'); return false; }
    if(ed<=sd) { alert('结束时间必须晚于开始时间'); return false; }
    if((ed-sd)/(86400000)>30) { alert('时间跨度不超过30天'); return false; }
    return true;
}
function submitTask() {
    if(!validateForm()) return;
    recomputeAllDomains();
    const params = {
        start_year:parseInt(document.getElementById('startDate').value.split('-')[0]),
        start_month:parseInt(document.getElementById('startDate').value.split('-')[1]),
        start_day:parseInt(document.getElementById('startDate').value.split('-')[2]),
        start_hour:parseInt(document.getElementById('startHour').value),
        end_year:parseInt(document.getElementById('endDate').value.split('-')[0]),
        end_month:parseInt(document.getElementById('endDate').value.split('-')[1]),
        end_day:parseInt(document.getElementById('endDate').value.split('-')[2]),
        end_hour:parseInt(document.getElementById('endHour').value),
        ref_lat:parseFloat(document.getElementById('refLat').value),
        ref_lon:parseFloat(document.getElementById('refLon').value),
    };
    params.data_source = document.getElementById('dataSource').value;
    params.execution_mode = document.getElementById('executionMode').value;
    params.gfs_file_interval_hours = parseInt(document.getElementById('gfsFileIntervalHours').value || '6');
    params.assimilation_scheme = document.getElementById('assimilationScheme').value || 'off';
    const physPreset = document.getElementById('physicsPreset').value;
    if(physPreset&&PHYSICS_PRESETS_JS[physPreset]) params.physics_preset = physPreset;
    let invalidPhysics = false;
    ['mp_physics','cu_physics','ra_lw_physics','ra_sw_physics','bl_pbl_physics','sf_sfclay_physics','sf_surface_physics','sf_urban_physics','num_soil_layers','num_land_cat','radt','num_metgrid_levels'].forEach(k=>{
        const el=document.getElementById(k);
        if(!el || invalidPhysics) return;
        const val = parseInt(el.value);
        if(Number.isNaN(val)) { invalidPhysics = true; return; }
        params[k]=val;
    });
    if(invalidPhysics) { alert('物理参数未初始化，请刷新页面后重试'); return; }
    params.max_dom = domainConfigs.length;
    domainConfigs.forEach((d,i)=>{
        const lvl=i+1;
        params['dx_d0'+lvl]=d.dx; params['dy_d0'+lvl]=d.dx;
        params['e_we_d0'+lvl]=d.e_we; params['e_sn_d0'+lvl]=d.e_sn;
        if(i>0){
            params['i_parent_start_d0'+lvl]=d.i_parent_start;
            params['j_parent_start_d0'+lvl]=d.j_parent_start;
            params['grid_ratio_d0'+lvl]=d.grid_ratio;
        }
    });

    fetch('/submit', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(params)})
    .then(fetchJsonOrError)
    .then(data=>{
        if(data.error){alert(data.error);return;}
        window.location.href = '/task/' + data.task_id;
    }).catch(e=>alert(e.message));
}

// ==================== 多任务管理 ====================
function startTaskPolling(taskId) {
    if (!activeTasks[taskId]) {
        activeTasks[taskId] = {id:taskId, status:'pending', logs:[], viz_url:null, es:null};
    }
    addTaskTab(taskId);
    selectTask(taskId);
    const es = new EventSource('/stream/'+taskId);
    activeTasks[taskId].es = es;
    es.onmessage = function(e) {
        const data = JSON.parse(e.data);
        const t = activeTasks[taskId]; if(!t) return;
        t.status = data.status; t.current_step = data.current_step; t.log = data.log;
        if(data.logs) t.logs = data.logs;
        if(data.viz_url) t.viz_url = data.viz_url;
        updateTaskTab(taskId);
        if(selectedTaskId===taskId) updateTaskDetail(taskId);
        if(data.status==='done'||data.status==='error'||data.status==='cancelled') {
            es.close(); t.es = null;
            updateTaskTab(taskId);
            if(data.status==='done'&&data.viz_url) { t.viz_url=data.viz_url; if(selectedTaskId===taskId) updateTaskDetail(taskId); }
            showTaskEndModal(taskId, data);
        }
    };
    es.onerror = ()=>{ es.close(); const t=activeTasks[taskId]; if(t) t.es=null; };
}
function addTaskTab(taskId) {
    if (document.getElementById('tab_'+taskId)) return;
    const tab = document.createElement('div');
    tab.className='task-tab'; tab.id='tab_'+taskId;
    tab.onclick = ()=>selectTask(taskId);
    tab.innerHTML = `<span class="tab-status">⏳</span><span class="tab-label">任务 ${taskId.slice(0,6)}</span><span class="tab-close" onclick="event.stopPropagation();removeTask('${taskId}')">×</span>`;
    document.getElementById('taskTabs').appendChild(tab);
    document.getElementById('taskBar').classList.add('active');
}
function selectTask(taskId) {
    selectedTaskId = taskId;
    document.querySelectorAll('.task-tab').forEach(t=>t.classList.remove('active'));
    const tab = document.getElementById('tab_'+taskId); if(tab) tab.classList.add('active');
    document.getElementById('taskDetail').classList.add('active');
    updateTaskDetail(taskId);
}
function updateTaskTab(taskId) {
    const tab = document.getElementById('tab_'+taskId); if(!tab) return;
    const t = activeTasks[taskId]; if(!t) return;
    const statusIcons = {pending:'⏳',running:'🔄',done:'✅',error:'❌',cancelled:'⏹'};
    tab.querySelector('.tab-status').textContent = statusIcons[t.status]||'⏳';
    const stepNames = ['检查','本地','密码','传输','WRF','下载','可视化'];
    const step = (t.current_step||0);
    tab.querySelector('.tab-label').textContent = `任务${taskId.slice(0,6)} ${stepNames[step]||''}`;
    if(t.status==='done') tab.querySelector('.tab-label').textContent = `任务${taskId.slice(0,6)} 完成`;
}
function updateTaskDetail(taskId) {
    const t = activeTasks[taskId]; if(!t) return;
    const stepNames = ['检查参数','本地处理','等待密码','传输脚本','WRF模拟','下载结果','生成可视化'];
    const stepIcons = ['🔍','📂','🔐','📤','🖥','📥','🎨'];
    let stepsHtml = '<ul class="steps">';
    for(let i=0;i<7;i++) {
        let cls = ''; let icon = stepIcons[i];
        if(i<(t.current_step||0)) cls='done';
        else if(i===(t.current_step||0)&&t.status==='running') cls='active';
        else if(t.status==='error'&&i===(t.current_step||0)) cls='error';
        stepsHtml += `<li class="${cls}"><span class="step-icon">${icon}</span><div class="step-label">${stepNames[i]}</div></li>`;
    }
    stepsHtml += '</ul>';
    document.getElementById('taskDetailSteps').innerHTML = stepsHtml;
    // 日志终端
    const term = document.getElementById('taskTerminal');
    const termContent = document.getElementById('terminalContent');
    if(t.logs&&t.logs.length>0) {
        term.classList.add('active');
        termContent.innerHTML = t.logs.map(l=>{
            let cls='log-line';
            if(l.text.startsWith('[错误')||l.text.startsWith('[ERROR')) cls+=' log-err';
            else if(l.text.startsWith('[成功')||l.text.startsWith('[系统]')) cls+=' log-ok';
            else if(l.text.startsWith('[轮询')||l.text.startsWith('[下载')) cls+=' log-warn';
            return `<div class="${cls}"><span class="log-time">${l.time}</span>${l.text.replace(/</g,'&lt;')}</div>`;
        }).join('');
        term.scrollTop = term.scrollHeight;
    }
    // 按钮
    document.getElementById('cancelTaskBtn').style.display = (t.status==='running'||t.status==='pending')?'inline-block':'none';
    document.getElementById('viewResultBtn').style.display = (t.status==='done'&&t.viz_url)?'inline-block':'none';
}
function cancelActiveTask() {
    if(!selectedTaskId) return;
    if(!confirm('确定要结束此任务吗？')) return;
    fetch('/cancel/'+selectedTaskId, {method:'POST'}).then(()=>{
        const taskId = selectedTaskId;
        const t=activeTasks[taskId]; if(t){t.status='cancelled'; if(t.es)t.es.close();}
        updateTaskTab(taskId); updateTaskDetail(taskId);
        showTaskEndModal(taskId, {status:'cancelled'});
    });
}
function viewTaskResult() {
    const t=activeTasks[selectedTaskId]; if(t&&t.viz_url) window.open(t.viz_url,'_blank');
}
function showTaskEndModal(taskId, data) {
    selectedTaskId = taskId;
    const t = activeTasks[taskId] || data;
    const modal = document.getElementById('taskEndModal');
    const title = document.getElementById('taskEndTitle');
    const message = document.getElementById('taskEndMessage');
    const resultBtn = document.getElementById('taskEndResultBtn');
    resultBtn.style.display = 'none';
    if (data.status === 'done') {
        title.textContent = '任务已完成';
        message.textContent = '可视化结果已生成，可以查看结果或返回首页。';
        if (t.viz_url) resultBtn.style.display = 'inline-block';
    } else if (data.status === 'cancelled') {
        title.textContent = '任务已取消';
        message.textContent = '当前任务已停止，可以返回首页。';
    } else {
        title.textContent = '任务失败';
        message.textContent = data.error || t.remote_error_summary || '任务执行失败，请查看运行日志。';
    }
    modal.classList.add('active');
}
function removeTask(taskId) {
    if(activeTasks[taskId]&&activeTasks[taskId].status==='running') {
        if(!confirm('任务仍在运行，确定要移除吗？')) return;
        fetch('/cancel/'+taskId, {method:'POST'});
    }
    const t=activeTasks[taskId]; if(t&&t.es) t.es.close();
    delete activeTasks[taskId];
    const tab=document.getElementById('tab_'+taskId); if(tab) tab.remove();
    if(selectedTaskId===taskId) {
        selectedTaskId=null;
        document.getElementById('taskDetail').classList.remove('active');
        const remaining=Object.keys(activeTasks);
        if(remaining.length>0) selectTask(remaining[0]);
    }
    if(Object.keys(activeTasks).length===0) document.getElementById('taskBar').classList.remove('active');
}

// ==================== 密码模态框 ====================
function askPassword(cb) { hpcPasswordCallback=cb; document.getElementById('passwordModal').classList.add('active'); }
function confirmPassword() { window._hpcPassword=document.getElementById('hpcPassword').value; document.getElementById('passwordModal').classList.remove('active'); if(hpcPasswordCallback) hpcPasswordCallback(); }
function cancelPassword() { document.getElementById('passwordModal').classList.remove('active'); hpcPasswordCallback=null; if(currentTaskId) fetch('/cancel/'+currentTaskId,{method:'POST'}); }

// ==================== 历史任务 ====================
async function loadHistory() {
    try {
        const data=await fetch('/api/history').then(fetchJsonOrError);
        const el=document.getElementById('historyList');
        if(!data.length){el.innerHTML='<div class="hist-empty">暂无历史任务</div>';return data;}
        el.innerHTML = data.map(item=>{
            const sd=item.start, ed=item.end;
            const startStr=`${sd.slice(0,4)}-${sd.slice(4,6)}-${sd.slice(6,8)}`, endStr=`${ed.slice(0,4)}-${ed.slice(4,6)}-${ed.slice(6,8)}`;
            const vizId = item.sig || item.dir_name;
            const deleteButton = vizId === 'default' ? '' : `<button class="hist-delete" onclick="event.stopPropagation();deleteHistory('${vizId}')">删除</button>`;
            return `<div class="hist-item" onclick="loadHistoryViz('${vizId}')">
                <div class="hist-item-row">
                    <div class="hist-main">
                        <div class="h-date">${startStr} ~ ${endStr}</div>
                        <div class="h-coord">${item.display_id || `${item.lat}, ${item.lon}`}</div>
                        <div class="h-coord">${item.data_source ? item.data_source.toUpperCase() + ' · ' : ''}${item.max_dom || 1}层 · ${item.lat}, ${item.lon}</div>
                        <div>${item.has_viz?'<span class="h-status ok">查看</span>':'<span class="h-status wait">生成</span>'}</div>
                    </div>
                    ${deleteButton}
                </div>
            </div>`;
        }).join('');
        return data;
    } catch(e) { document.getElementById('historyList').innerHTML='<div class="hist-empty">加载失败</div>'; return []; }
}
async function loadHistoryViz(vizId) {
    try {
        await loadVizById(vizId);
    } catch(e) { alert(e.message || '数据加载失败'); }
}
async function deleteHistory(vizId) {
    if(!vizId) return;
    if(!confirm('确定删除此历史结果吗？删除后不可恢复。')) return;
    const r = await fetch('/api/history/'+encodeURIComponent(vizId), {method:'DELETE'});
    try {
        await fetchJsonOrError(r);
    } catch(e) { alert(e.message || '删除失败'); return; }
    await loadHistory();
    const currentResult = new URLSearchParams(window.location.search).get('viz');
    if(currentResult === vizId) window.location.href = '/';
}
async function loadRunningTasks() {
    const el = document.getElementById('runningTaskList');
    if(!el) return;
    try {
        const data = await fetch('/api/tasks').then(fetchJsonOrError);
        if(!data.length) { el.innerHTML = '<div class="hist-empty">暂无运行中任务</div>'; return; }
        const labels = {pending:'等待中',running:'运行中',password:'等待密码'};
        el.innerHTML = data.map(t => {
            const p = t.params || {};
            const title = `任务 ${t.id.slice(0, 8)} · ${labels[t.status] || t.status}`;
            const meta = `${p.start_year || ''}-${String(p.start_month || '').padStart(2,'0')}-${String(p.start_day || '').padStart(2,'0')} 至 ${p.end_year || ''}-${String(p.end_month || '').padStart(2,'0')}-${String(p.end_day || '').padStart(2,'0')}`;
            return `<a class="running-item" href="/task/${t.id}"><div class="running-title">${title}</div><div class="running-meta">${meta}</div></a>`;
        }).join('');
    } catch(e) {
        el.innerHTML = '<div class="hist-empty">加载失败</div>';
    }
}

// ==================== 初始化 ====================
window.addEventListener('DOMContentLoaded', async ()=>{
    initDefaultDates();
    onExecutionModeChange();
    const params = new URLSearchParams(window.location.search);
    const initialViz = params.get('viz');
    let historyItems = [];
    try {
        historyItems = await loadHistory() || [];
    } catch(e) {
        historyItems = [];
    }
    if(initialViz) {
        loadHistoryViz(initialViz);
    } else {
        loadDefaultViz(historyItems);
    }
    loadRunningTasks();
    setInterval(loadRunningTasks, 5000);
});
</script>
</body>
</html>
"""

CONFIG_HTML = (
    INDEX_HTML
    .replace(
        "@media (max-width: 1000px) { .layout { flex-direction: column; } .sidebar { width: auto; } }",
        ".config-page .sidebar, .config-page #taskBar, .config-page #passwordModal { display: none !important; }\n"
        ".config-page .main { max-width: 1050px; margin: 0 auto; }\n"
        ".config-page .layout { justify-content: center; }\n"
        "@media (max-width: 1000px) { .layout { flex-direction: column; } .sidebar { width: auto; } }",
    )
    .replace("<body>", '<body class="config-page">')
    .replace(
        "window.addEventListener('DOMContentLoaded', async ()=>{\n"
        "    initDefaultDates();\n"
        "    onExecutionModeChange();\n"
        "    const params = new URLSearchParams(window.location.search);\n"
        "    const initialViz = params.get('viz');\n"
        "    let historyItems = [];\n"
        "    try {\n"
        "        historyItems = await loadHistory() || [];\n"
        "    } catch(e) {\n"
        "        historyItems = [];\n"
        "    }\n"
        "    if(initialViz) {\n"
        "        loadHistoryViz(initialViz);\n"
        "    } else {\n"
        "        loadDefaultViz(historyItems);\n"
        "    }\n"
        "    loadRunningTasks();\n"
        "    setInterval(loadRunningTasks, 5000);\n"
        "});",
        "window.addEventListener('DOMContentLoaded', async ()=>{\n"
        "    initDefaultDates();\n"
        "    onExecutionModeChange();\n"
        "    openConfigPanel();\n"
        "    await restoreRetryTask();\n"
        "});",
    )
)

TASK_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>任务跟踪 - WRF 气象数据可视化系统</title>
<style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f0f2f5; color: #333; }
.header { background: linear-gradient(135deg, #1a73e8, #0d47a1); color: #fff; padding: 14px 24px; display: flex; justify-content: space-between; align-items: center; }
.header h1 { font-size: 20px; }
.header p { font-size: 13px; opacity: .85; }
.wrap { max-width: 1180px; margin: 18px auto; padding: 0 15px; }
.task-grid { display: grid; grid-template-columns: minmax(0, 1fr) 320px; gap: 15px; align-items: start; }
.card { background: #fff; border-radius: 10px; box-shadow: 0 2px 8px rgba(0,0,0,.1); padding: 20px; margin-bottom: 15px; }
.task-head { display: flex; justify-content: space-between; gap: 16px; align-items: flex-start; margin-bottom: 14px; flex-wrap: wrap; }
.task-id { font-family: "SF Mono", Menlo, monospace; color: #555; font-size: 13px; }
.badge { display: inline-block; padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; background: #e3f2fd; color: #0d47a1; }
.badge.done { background: #e8f5e9; color: #2e7d32; }
.badge.error { background: #ffebee; color: #c62828; }
.badge.cancelled { background: #eeeeee; color: #555; }
.flow-steps { list-style: none; padding: 0; position: relative; }
.flow-steps li { position: relative; display: flex; gap: 10px; padding: 8px 0 12px 0; font-size: 14px; }
.flow-steps li:not(:last-child)::after { content: ""; position: absolute; left: 13px; top: 31px; bottom: -3px; width: 2px; background: #d8dde8; }
.flow-steps li.done:not(:last-child)::after { background: #66bb6a; }
.flow-steps li.active:not(:last-child)::after { background: linear-gradient(#1a73e8, #d8dde8); }
.step-icon { z-index: 1; flex: 0 0 28px; height: 28px; border-radius: 999px; background: #eef1f7; color: #556; display: flex; align-items: center; justify-content: center; font-size: 12px; font-weight: 800; }
.flow-steps li.done .step-icon { background: #66bb6a; color: #fff; }
.flow-steps li.active .step-icon { background: #1a73e8; color: #fff; }
.flow-steps li.error .step-icon { background: #e53935; color: #fff; }
.step-label { flex: 1; }
.step-title { font-weight: 700; color: #333; }
.step-state { margin-top: 2px; font-size: 12px; color: #777; }
.terminal { background: #1e1e1e; color: #d4d4d4; padding: 12px; border-radius: 8px; font-family: "SF Mono", Menlo, monospace; font-size: 12px; height: 330px; overflow-y: auto; white-space: pre-wrap; word-break: break-word; }
.log-toolbar { display:flex; justify-content:space-between; gap:10px; align-items:center; margin-bottom:10px; flex-wrap:wrap; }
.log-tabs { display:flex; gap:6px; flex-wrap:wrap; }
.log-tab { border:1px solid #d8deea; background:#f7f9fc; color:#333; padding:6px 10px; border-radius:7px; font-size:12px; font-weight:700; cursor:pointer; }
.log-tab.active { background:#1a73e8; border-color:#1a73e8; color:#fff; }
.log-tools { display:flex; gap:8px; align-items:center; }
.btn-small { padding:7px 10px; border-radius:7px; font-size:12px; }
.progress-line { color:#666; font-size:12px; margin-bottom:8px; min-height:16px; }
.log-line { padding: 1px 0; }
.log-time { color: #6a9955; margin-right: 8px; }
.log-ok { color: #4ec9b0; }
.log-warn { color: #dcdcaa; }
.log-err { color: #f48771; }
.actions { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 14px; }
.btn { padding: 10px 18px; border-radius: 8px; font-size: 14px; font-weight: 700; border: none; cursor: pointer; text-decoration: none; display: inline-block; }
.btn-primary { background: #1a73e8; color: #fff; }
.btn-secondary { background: #e8eaf6; color: #333; }
.btn-danger { background: #e53935; color: #fff; }
.password-box { display: none; border: 1px solid #ffe0b2; background: #fff8e1; border-radius: 8px; padding: 14px; margin-bottom: 15px; }
.password-box.active { display: block; }
.password-row { display: flex; gap: 8px; margin-top: 8px; }
.password-row input { flex: 1; padding: 10px 12px; border: 1px solid #ddd; border-radius: 8px; font-size: 14px; }
.param-list { display: grid; gap: 10px; font-size: 13px; }
.param-row { display: flex; justify-content: space-between; gap: 10px; border-bottom: 1px solid #eee; padding-bottom: 8px; }
.param-row span:first-child { color: #666; }
.domain-pill { display: block; margin-top: 6px; padding: 6px 8px; border-radius: 6px; background: #f5f8ff; color: #0d47a1; font-family: "SF Mono", Menlo, monospace; font-size: 12px; }
.final-modal-overlay { display:none; position:fixed; inset:0; background:rgba(0,0,0,.45); z-index:9999; align-items:center; justify-content:center; padding:20px; }
.final-modal-overlay.active { display:flex; }
.final-modal { background:#fff; border-radius:12px; padding:22px; max-width:480px; width:100%; box-shadow:0 18px 60px rgba(0,0,0,.25); }
.final-modal h3 { font-size:18px; margin-bottom:8px; }
.final-modal p { color:#555; font-size:14px; line-height:1.6; margin-bottom:14px; }
.final-modal-actions { display:flex; gap:10px; justify-content:flex-end; flex-wrap:wrap; }
@media (max-width: 900px) { .task-grid { grid-template-columns: 1fr; } }
@media (max-width: 600px) { .password-row { flex-direction: column; } .header { align-items: flex-start; flex-direction: column; gap: 6px; } .header-actions { justify-content: flex-start; } }
</style>
</head>
<body>
<div class="header">
    <div><h1>WRF 任务跟踪</h1><p>参数检查 · 超算模拟 · 下载结果 · 生成可视化</p></div>
    <div class="header-actions">
        <a class="btn btn-secondary" id="headerRetryConfig" href="/config">返回配置页面</a>
        <a class="btn btn-secondary" href="/">返回首页</a>
    </div>
</div>
<div class="wrap">
    <div class="task-grid">
    <div>
        <div class="card">
            <div class="task-head">
                <div>
                    <h2>任务状态</h2>
                    <div class="task-id" id="taskId"></div>
                </div>
                <span class="badge" id="taskStatus">加载中</span>
            </div>
            <div class="password-box" id="passwordBox">
                <strong>需要超算密码</strong>
                <div style="font-size:13px;color:#666;margin-top:4px;">密码只发送给当前任务，不会出现在任务列表 API 中。</div>
                <div class="password-row">
                    <input type="password" id="hpcPassword" placeholder="输入超算 chaosuan 登录密码" onkeydown="if(event.key==='Enter')submitPassword()">
                    <button class="btn btn-primary" onclick="submitPassword()">提交密码</button>
                </div>
            </div>
            <div class="actions">
                <button class="btn btn-danger" id="cancelBtn" onclick="cancelTask()">结束任务</button>
                <a class="btn btn-primary" id="resultBtn" style="display:none;" href="/">查看结果</a>
                <a class="btn btn-secondary" id="actionRetryConfig" href="/config">返回配置页面</a>
                <a class="btn btn-secondary" href="/">返回首页</a>
            </div>
        </div>
        <div class="card">
            <div class="log-toolbar">
                <h2 style="font-size:16px;">运行日志</h2>
                <div class="log-tools">
                    <button class="btn btn-secondary btn-small" id="refreshToggle" onclick="toggleRefresh()">暂停刷新</button>
                </div>
            </div>
            <div class="log-tabs" id="logTabs"></div>
            <div class="progress-line" id="progressLine"></div>
            <div class="terminal" id="terminal"></div>
        </div>
    </div>
    <div>
        <div class="card">
            <h2 style="font-size:16px;margin-bottom:10px;">任务流程</h2>
            <ul class="flow-steps" id="steps"></ul>
        </div>
        <div class="card">
            <h2 style="font-size:16px;margin-bottom:10px;">配置参数</h2>
            <div id="paramSummary" class="param-list">加载中...</div>
        </div>
    </div>
    </div>
</div>
<div class="final-modal-overlay" id="finalModal">
    <div class="final-modal">
        <h3 id="finalTitle">任务结束</h3>
        <p id="finalMessage"></p>
        <div class="final-modal-actions">
            <a class="btn btn-primary" id="finalResultBtn" href="/" style="display:none;">查看结果</a>
            <a class="btn btn-secondary" id="modalRetryConfig" href="/config">返回配置页面</a>
            <a class="btn btn-secondary" href="/">返回首页</a>
        </div>
    </div>
</div>
<script>
const TASK_ID = "__TASK_ID__";
const STEP_NAMES = ['准备数据','WPS处理','WRF运行','下载结果','生成可视化','完成'];
const STEP_ICONS = ['准备','WPS','WRF','下载','生成','完成'];
let task = null;
let es = null;
let finalAlertShown = false;
let activeLogSource = 'summary';
let refreshPaused = false;
const LOG_SOURCE_LABELS = {summary:'摘要', data:'数据', wps:'WPS', wrf:'WRF', diagnostic:'诊断', all:'全部'};

function statusLabel(status) {
    return {pending:'等待中',running:'运行中',password:'等待密码',done:'已完成',error:'失败',cancelled:'已取消'}[status] || status;
}
function normalizedStatus(t) {
    if (t && t.needs_password && t.status !== 'done' && t.status !== 'error' && t.status !== 'cancelled') return 'password';
    return t ? t.status : 'pending';
}
function renderTask(t) {
    if (refreshPaused) return;
    task = t;
    const status = normalizedStatus(t);
    document.getElementById('taskId').textContent = t.display_id || TASK_ID;
    const badge = document.getElementById('taskStatus');
    badge.textContent = statusLabel(status);
    badge.className = 'badge ' + (t.status || '');
    document.getElementById('passwordBox').classList.toggle('active', !!t.needs_password && t.status !== 'cancelled');
    document.getElementById('cancelBtn').style.display = ['pending','running','password'].includes(status) ? 'inline-block' : 'none';
    const resultBtn = document.getElementById('resultBtn');
    if (t.status === 'done' && t.viz_url) {
        const vizId = t.viz_url.split('/').pop();
        resultBtn.href = '/?viz=' + encodeURIComponent(vizId);
        resultBtn.style.display = 'inline-block';
    } else {
        resultBtn.style.display = 'none';
    }
    renderSteps(t);
    renderLogTabs(t);
    renderLogsForSource(t);
    renderParams(t.params_summary || {});
    if (['done','error','cancelled'].includes(t.status)) {
        if (es) es.close();
        showFinalAlert(t);
    }
}
function renderLogTabs(t) {
    const tabs = ['summary','data','wps','wrf','diagnostic','all'];
    const sources = t.log_sources || {};
    if (activeLogSource !== 'all' && activeLogSource !== 'summary' && !(sources[activeLogSource] || []).length) {
        activeLogSource = 'summary';
    }
    document.getElementById('logTabs').innerHTML = tabs.map(key => {
        const count = key === 'summary' ? (t.logs || []).length : key === 'all' ? countAllLogs(t) : (sources[key] || []).length;
        const cls = key === activeLogSource ? 'log-tab active' : 'log-tab';
        return `<button class="${cls}" onclick="setLogSource('${key}')">${LOG_SOURCE_LABELS[key]} ${count ? count : ''}</button>`;
    }).join('');
}
function countAllLogs(t) {
    const sources = t.log_sources || {};
    const seen = new Set();
    let count = 0;
    Object.values(sources).forEach(list => (list || []).forEach(item => {
        const key = `${item.time || ''}|${item.text || ''}|${item.source || ''}`;
        if (!seen.has(key)) { seen.add(key); count++; }
    }));
    return Math.max(count, (t.logs || []).length);
}
function setLogSource(source) {
    activeLogSource = source;
    if (task) {
        renderLogTabs(task);
        renderLogsForSource(task);
    }
}
function toggleRefresh() {
    refreshPaused = !refreshPaused;
    document.getElementById('refreshToggle').textContent = refreshPaused ? '继续刷新' : '暂停刷新';
    if (!refreshPaused) fetchTask().catch(()=>{});
}
function logsForSource(t) {
    if (activeLogSource === 'summary') return t.logs || [];
    const sources = t.log_sources || {};
    if (activeLogSource !== 'all') return sources[activeLogSource] || [];
    const merged = [];
    const seen = new Set();
    Object.values(sources).forEach(list => (list || []).forEach(item => {
        const key = `${item.time || ''}|${item.text || ''}|${item.source || ''}`;
        if (!seen.has(key)) { seen.add(key); merged.push(item); }
    }));
    return merged.length ? merged : (t.logs || []);
}
function renderLogsForSource(t) {
    const progress = document.getElementById('progressLine');
    const countText = t.wrfout_counts ? Object.entries(t.wrfout_counts).map(([k,v])=>`${k}:${v}`).join(' · ') : '';
    progress.textContent = [t.progress_message || t.log || '', countText ? `输出文件 ${countText}` : ''].filter(Boolean).join(' | ');
    renderLogs(logsForSource(t));
}
function renderParams(summary) {
    const box = document.getElementById('paramSummary');
    if (!summary || !Object.keys(summary).length) { box.textContent = '暂无参数'; return; }
    const domains = (summary.domains || []).map(d => `<span class="domain-pill">${d.id}: dx=${d.dx}m, ${d.e_we}×${d.e_sn}</span>`).join('');
    const gfs = summary.gfs ? `<div class="param-row"><span>GFS Cycle</span><strong>${summary.gfs.cycle || '-'}</strong></div><div class="param-row"><span>任务所需 GFS</span><strong>${summary.gfs.forecast_range || '-'} / ${summary.gfs.interval_hours || '-'}小时 / ${summary.gfs.file_count || 0} 个文件</strong></div><div class="param-row"><span>72小时预取</span><strong>${summary.gfs.prefetch_range || '-'} / ${summary.gfs.prefetch_file_count || 0} 个文件</strong></div>` : '';
    box.innerHTML = `
        <div class="param-row"><span>执行方式</span><strong>${summary.execution_mode || '-'}</strong></div>
        <div class="param-row"><span>数据源</span><strong>${summary.data_source || '-'}</strong></div>
        <div class="param-row"><span>时间</span><strong>${summary.time_range || '-'}</strong></div>
        ${gfs}
        <div class="param-row"><span>同化方案</span><strong>${summary.assimilation || '关闭'}</strong></div>
        <div class="param-row"><span>中心点</span><strong>${summary.center || '-'}</strong></div>
        <div class="param-row"><span>嵌套层</span><strong>${summary.max_dom || '-'}</strong></div>
        <div>${domains}</div>
        <div class="param-row"><span>物理方案</span><strong>MP ${summary.physics?.mp ?? '-'} / CU ${summary.physics?.cu ?? '-'}</strong></div>
    `;
}
function renderSteps(t) {
    const current = t.current_step || 0;
    const html = STEP_NAMES.map((name, i) => {
        let cls = '';
        if (i < current || t.status === 'done') cls = 'done';
        if (i === current && ['pending','running','password'].includes(normalizedStatus(t))) cls = 'active';
        if (t.status === 'error' && i === current) cls = 'error';
        if (t.status === 'cancelled' && i === current) cls = 'error';
        const state = cls === 'done' ? '已完成' : cls === 'active' ? '进行中' : cls === 'error' ? '异常' : '等待中';
        return `<li class="${cls}"><span class="step-icon">${i+1}</span><div class="step-label"><div class="step-title">${name}</div><div class="step-state">${state}</div></div></li>`;
    }).join('');
    document.getElementById('steps').innerHTML = html;
}
function renderLogs(logs) {
    const term = document.getElementById('terminal');
    const nearBottom = term.scrollHeight - term.scrollTop - term.clientHeight < 24;
    if (!logs.length) { term.textContent = '暂无日志'; return; }
    term.innerHTML = logs.map(l => {
        let cls = 'log-line';
        const text = String(l.text || '').replace(/</g, '&lt;');
        if (text.startsWith('[错误') || text.startsWith('[ERROR')) cls += ' log-err';
        else if (text.startsWith('[成功') || text.startsWith('[系统]')) cls += ' log-ok';
        else if (text.startsWith('[轮询') || text.startsWith('[下载')) cls += ' log-warn';
        const source = l.source && activeLogSource === 'all' ? `<span class="log-time">[${l.source}]</span>` : '';
        return `<div class="${cls}"><span class="log-time">${l.time || ''}</span>${source}${text}</div>`;
    }).join('');
    if (nearBottom) term.scrollTop = term.scrollHeight;
}
function showFinalAlert(t) {
    if (finalAlertShown) return;
    finalAlertShown = true;
    const modal = document.getElementById('finalModal');
    const title = document.getElementById('finalTitle');
    const message = document.getElementById('finalMessage');
    const resultBtn = document.getElementById('finalResultBtn');
    resultBtn.style.display = 'none';
    if (t.status === 'done') {
        title.textContent = '任务已完成';
        message.textContent = '可视化结果已生成，可以查看结果或返回首页。';
        if (t.viz_url) {
            const vizId = t.viz_url.split('/').pop();
            resultBtn.href = '/?viz=' + encodeURIComponent(vizId);
            resultBtn.style.display = 'inline-block';
        }
    } else if (t.status === 'cancelled') {
        title.textContent = '任务已取消';
        message.textContent = '当前任务已停止，可以返回首页。';
    } else {
        title.textContent = '任务失败';
        const logs = t.logs || [];
        const recentErr = logs.map(l=>String(l.text||'')).filter(x=>x.includes('错误') || x.includes('ERROR') || x.includes('failed') || x.includes('失败')).slice(-1)[0];
        message.textContent = t.error || t.remote_error_summary || recentErr || '任务执行失败，请查看运行日志。';
    }
    modal.classList.add('active');
}
async function fetchTask() {
    const r = await fetch('/api/tasks/' + TASK_ID);
    if (!r.ok) throw new Error('任务不存在');
    renderTask(await r.json());
}
function startStream() {
    es = new EventSource('/stream/' + TASK_ID);
    es.onmessage = event => {
        const data = JSON.parse(event.data);
        renderTask(Object.assign({}, task || {}, data, {id: TASK_ID}));
    };
    es.onerror = () => {
        if (es) es.close();
        setTimeout(() => { if (!task || !['done','error','cancelled'].includes(task.status)) { fetchTask().catch(()=>{}); startStream(); } }, 3000);
    };
}
async function submitPassword() {
    const password = document.getElementById('hpcPassword').value;
    if (!password) { alert('请输入密码'); return; }
    const r = await fetch('/password', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({task_id:TASK_ID, password})});
    if (!r.ok) { alert('密码提交失败'); return; }
    document.getElementById('hpcPassword').value = '';
    await fetchTask();
}
async function cancelTask() {
    if (!confirm('确定要结束此任务吗？')) return;
    await fetch('/cancel/' + TASK_ID, {method:'POST'});
    renderTask(Object.assign({}, task || {}, {id:TASK_ID, status:'cancelled'}));
}
window.addEventListener('DOMContentLoaded', async () => {
    const retryUrl = '/config?retry_task=' + encodeURIComponent(TASK_ID);
    ['headerRetryConfig', 'actionRetryConfig', 'modalRetryConfig'].forEach(id => {
        const link = document.getElementById(id);
        if (link) link.href = retryUrl;
    });
    try {
        await fetchTask();
        if (!['done','error','cancelled'].includes(task.status)) startStream();
    } catch(e) {
        document.getElementById('taskStatus').textContent = '任务不存在';
        document.getElementById('steps').innerHTML = '<li class="error"><span class="step-icon">错误</span><div class="step-label">任务不存在或服务已重启</div></li>';
        document.getElementById('cancelBtn').style.display = 'none';
    }
});
</script>
</body>
</html>
"""


# === 工具函数 ===

def params_equal(a, b, keys=None):
    """比较两组参数是否一致"""
    if keys is None:
        keys = ["start_year", "start_month", "start_day", "start_hour",
                "end_year", "end_month", "end_day", "end_hour",
                "ref_lat", "ref_lon"]
    return all(a.get(k) == b.get(k) for k in keys)


VIZ_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


# 页面始终展示同一条任务链路；运行环境内部可以有更多子步骤（例如
# workspace），但不能让本机与超算显示两套不同的阶段名称。
TASK_STAGE_STEPS = {
    "prepare": 0,
    "data": 0,
    "workspace": 0,
    "wps": 1,
    "wrf": 2,
    "hpc_run": 2,  # 兼容已存在的任务记录
    "download": 3,
    "viz": 4,
    "done": 5,
}


def _update_task_stage(task, stage, log=""):
    """按统一阶段契约更新页面进度。"""
    _update_step(task, TASK_STAGE_STEPS.get(stage, 0), stage, log=log)


def _expected_wrfout_count(params):
    """当前 namelist 按小时输出，返回每个域至少应有的输出数量。"""
    start_dt, end_dt = params_to_dt_range(params)
    return int((end_dt - start_dt).total_seconds() / 3600) + 1


def _validate_wrfout_outputs(params, wrfout_dir):
    """验证所有嵌套域的输出完整性，并返回各域文件列表。"""
    expected_count = _expected_wrfout_count(params)
    outputs = {}
    missing = []
    for domain_id in task_domain_levels(params):
        files = _filter_wrfout_files(wrfout_dir, domain_id, *params_to_dt_range(params))
        outputs[domain_id] = files
        if len(files) < expected_count:
            missing.append(f"{domain_id}: {len(files)}/{expected_count}")
    if missing:
        raise RuntimeError("WRF 输出不完整（" + "，".join(missing) + "）")
    return outputs


def _record_wrfout_counts(task, outputs, params):
    expected_count = _expected_wrfout_count(params)
    with tasks_lock:
        task["wrfout_counts"] = {
            domain_id: f"{len(files)}/{expected_count}"
            for domain_id, files in outputs.items()
        }


def _finalize_task_outputs(task, params, wrfout_dir, runtime_label):
    """两种运行环境共用的输出校验、可视化及完成处理。"""
    _append_log(task, f"[结果] 正在校验 {runtime_label} WRF 输出完整性...")
    outputs = _validate_wrfout_outputs(params, wrfout_dir)
    _record_wrfout_counts(task, outputs, params)
    counts = ", ".join(f"{domain_id}: {len(files)} 个" for domain_id, files in outputs.items())
    _append_log(task, f"[结果] WRF 输出校验通过（{counts}）")
    _update_task_stage(task, "viz", log="正在生成可视化结果...")
    viz_name = wrfout_tag(params)
    start_dt, end_dt = params_to_dt_range(params)
    run_viz_export(viz_name, start_dt=start_dt, end_dt=end_dt,
                   wrfout_dir=str(wrfout_dir),
                   ref_lat=params["ref_lat"], ref_lon=params["ref_lon"], params=params)
    _append_log(task, f"[结果] 可视化生成完成: /visualize/{viz_name}")
    _append_log(task, f"[结果] WRF 原始输出已保留: {wrfout_dir}")
    with tasks_lock:
        task["viz_url"] = f"/visualize/{viz_name}"
        details = task.setdefault("runtime_details", {})
        details["output_runtime"] = runtime_label
        details["viz_name"] = viz_name
        details["wrfout_dir"] = str(wrfout_dir)
    _finish_task(task)


def resolve_viz_dir(viz_id):
    """校验并解析 outdata/viz 下的单层可视化目录。"""
    if not viz_id or not VIZ_ID_RE.fullmatch(viz_id):
        return None
    base = (OUTPUT_DIR / "viz").resolve()
    target = (OUTPUT_DIR / "viz" / viz_id).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        return None
    return OUTPUT_DIR / "viz" / viz_id


def task_public_snapshot(task_id, task):
    """返回不含密码的任务状态快照。"""
    params = task.get("params") or {}
    safe_params = {
        key: params.get(key)
        for key in [
            "start_year", "start_month", "start_day", "start_hour",
            "end_year", "end_month", "end_day", "end_hour",
            "ref_lat", "ref_lon", "execution_mode", "data_source", "max_dom",
            "gfs_cache_mode", "gfs_cycle_date", "gfs_cycle_hour", "gfs_forecast_hours",
            "gfs_required_forecast_hours", "gfs_prefetch_forecast_hours",
        ]
        if key in params
    }
    for key in [
        "physics_preset", "gfs_file_interval_hours", "assimilation_scheme",
        "mp_physics", "cu_physics", "ra_lw_physics", "ra_sw_physics",
        "bl_pbl_physics", "sf_sfclay_physics", "sf_surface_physics",
        "sf_urban_physics", "num_soil_layers", "num_land_cat", "radt",
        "num_metgrid_levels",
    ]:
        if key in params:
            safe_params[key] = params[key]
    for level in range(1, 5):
        for field in ["dx", "dy", "e_we", "e_sn", "grid_ratio", "i_parent_start", "j_parent_start"]:
            key = f"{field}_d0{level}"
            if key in params:
                safe_params[key] = params[key]
    status = task.get("status", "pending")
    public_status = "password" if task.get("needs_password") and status not in {"done", "error", "cancelled"} else status
    return {
        "id": task_id,
        "display_id": task.get("display_id") or task_id,
        "status": public_status,
        "raw_status": status,
        "stage": task.get("stage", ""),
        "remote_stage": task.get("remote_stage", ""),
        "stage_status": task.get("stage_status", {}),
        "remote_error_summary": task.get("remote_error_summary", ""),
        "upload_method": task.get("upload_method", ""),
        "runtime_details": task.get("runtime_details", {}),
        "current_step": task.get("current_step", 0),
        "needs_password": bool(task.get("needs_password")),
        "log": task.get("log", ""),
        "logs": task.get("logs", []),
        "log_sources": task.get("log_sources", {}),
        "progress_message": task.get("progress_message", task.get("log", "")),
        "wrfout_counts": task.get("wrfout_counts", {}),
        "gfs_total_count": task.get("gfs_total_count", 0),
        "gfs_downloaded_count": task.get("gfs_downloaded_count", 0),
        "gfs_uploaded_count": task.get("gfs_uploaded_count", 0),
        "gfs_verified_count": task.get("gfs_verified_count", 0),
        "gfs_remote_reused_count": task.get("gfs_remote_reused_count", 0),
        "gfs_required_total_count": task.get("gfs_required_total_count", 0),
        "gfs_prefetch_total_count": task.get("gfs_prefetch_total_count", 0),
        "viz_url": task.get("viz_url", ""),
        "error": task.get("error"),
        "params": safe_params,
        "params_summary": task.get("params_summary") or task_params_summary(params),
    }


def task_domain_levels(params):
    max_dom = int(params.get("max_dom", 1) or 1)
    return [f"d0{i}" for i in range(1, max_dom + 1)]


def domain_signature(params):
    parts = []
    for i in range(1, int(params.get("max_dom", 1) or 1) + 1):
        dx = int(params.get(f"dx_d0{i}", 0) or 0)
        if dx >= 1000 and dx % 1000 == 0:
            dx_label = f"{dx // 1000}km"
        elif dx:
            dx_label = f"{dx}m"
        else:
            dx_label = "na"
        parts.append(f"d0{i}-{dx_label}")
    return "_".join(parts)


def task_display_id(params):
    source = str(params.get("data_source", "era5")).lower()
    start = f"{params['start_year']}{params['start_month']:02d}{params['start_day']:02d}{params.get('start_hour', 0):02d}"
    end = f"{params['end_year']}{params['end_month']:02d}{params['end_day']:02d}{params.get('end_hour', 0):02d}"
    lat = f"{float(params['ref_lat']):.3f}".rstrip("0").rstrip(".")
    lon = f"{float(params['ref_lon']):.3f}".rstrip("0").rstrip(".")
    dom = int(params.get("max_dom", 1) or 1)
    base = f"{source}_{start}-{end}_lat{lat}_lon{lon}_dom{dom}_{domain_signature(params)}"
    digest = hashlib.md5(json.dumps(params, sort_keys=True, ensure_ascii=True).encode()).hexdigest()[:6]
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", base)
    return f"{safe}_{digest}"


def task_params_summary(params):
    domains = []
    for i in range(1, int(params.get("max_dom", 1) or 1) + 1):
        domains.append({
            "id": f"D0{i}",
            "dx": int(params.get(f"dx_d0{i}", 0) or 0),
            "dy": int(params.get(f"dy_d0{i}", 0) or 0),
            "e_we": int(params.get(f"e_we_d0{i}", 0) or 0),
            "e_sn": int(params.get(f"e_sn_d0{i}", 0) or 0),
            "i_parent_start": int(params.get(f"i_parent_start_d0{i}", 1 if i == 1 else 0) or 0),
            "j_parent_start": int(params.get(f"j_parent_start_d0{i}", 1 if i == 1 else 0) or 0),
        })
    summary = {
        "execution_mode": "本地 Mac" if params.get("execution_mode") == "local" else "超算",
        "data_source": params.get("data_source", "era5").upper(),
        "time_range": (
            f"{params['start_year']}-{params['start_month']:02d}-{params['start_day']:02d} {params.get('start_hour', 0):02d}:00"
            f" ~ {params['end_year']}-{params['end_month']:02d}-{params['end_day']:02d} {params.get('end_hour', 0):02d}:00"
        ),
        "center": f"{float(params['ref_lat']):.3f}, {float(params['ref_lon']):.3f}",
        "max_dom": int(params.get("max_dom", 1) or 1),
        "domains": domains,
        "physics": {
            "mp": params.get("mp_physics"),
            "cu": params.get("cu_physics"),
            "pbl": params.get("bl_pbl_physics"),
            "surface": params.get("sf_surface_physics"),
        },
    }
    if params.get("data_source") == "gfs":
        hours = [int(h) for h in params.get("gfs_required_forecast_hours", params.get("gfs_forecast_hours", []))]
        prefetch_hours = [int(h) for h in params.get("gfs_prefetch_forecast_hours", hours)]
        summary["gfs"] = {
            "mode": params.get("gfs_cache_mode", ""),
            "cycle": f"{params.get('gfs_cycle_date', '')}/{params.get('gfs_cycle_hour', '')}Z",
            "forecast_range": f"f{hours[0]:03d} ~ f{hours[-1]:03d}" if hours else "",
            "interval_hours": int(params.get("gfs_file_interval_hours", GFS_DEFAULT_FILE_INTERVAL_HOURS) or GFS_DEFAULT_FILE_INTERVAL_HOURS),
            "file_count": len(hours),
            "prefetch_range": f"f{prefetch_hours[0]:03d} ~ f{prefetch_hours[-1]:03d}" if prefetch_hours else "",
            "prefetch_file_count": len(prefetch_hours),
        }
    scheme = params.get("assimilation_scheme", "off")
    summary["assimilation"] = ASSIMILATION_SCHEMES.get(scheme, ASSIMILATION_SCHEMES["off"])["label"]
    return summary


def build_task_config(task_id, params):
    domains = []
    for i in range(1, int(params.get("max_dom", 1) or 1) + 1):
        parent_id = 1 if i == 1 else i - 1
        if i == 1:
            parent_grid_ratio = 1
        else:
            parent_dx = int(params.get(f"dx_d0{i-1}", 0) or 0)
            child_dx = int(params.get(f"dx_d0{i}", 0) or 0)
            parent_grid_ratio = int(params.get(f"grid_ratio_d0{i}", 0) or ((parent_dx // child_dx) if child_dx else 1))
        domains.append({
            "id": f"d0{i}",
            "dx": int(params.get(f"dx_d0{i}", 0) or 0),
            "dy": int(params.get(f"dy_d0{i}", 0) or 0),
            "e_we": int(params.get(f"e_we_d0{i}", 0) or 0),
            "e_sn": int(params.get(f"e_sn_d0{i}", 0) or 0),
            "i_parent_start": int(params.get(f"i_parent_start_d0{i}", 1 if i == 1 else 6) or (1 if i == 1 else 6)),
            "j_parent_start": int(params.get(f"j_parent_start_d0{i}", 1 if i == 1 else 6) or (1 if i == 1 else 6)),
            "parent_id": parent_id,
            "parent_grid_ratio": parent_grid_ratio,
        })
    return {
        "task_id": task_id,
        "display_id": wrfout_tag(params),
        "data_source": params.get("data_source", "era5"),
        "time_range": {
            "start_year": params["start_year"],
            "start_month": params["start_month"],
            "start_day": params["start_day"],
            "start_hour": params["start_hour"],
            "end_year": params["end_year"],
            "end_month": params["end_month"],
            "end_day": params["end_day"],
            "end_hour": params["end_hour"],
        },
        "center": {
            "lat": float(params["ref_lat"]),
            "lon": float(params["ref_lon"]),
        },
        "max_dom": int(params.get("max_dom", 1) or 1),
        "domains": domains,
        "physics": {
            # WPS 的标准 GFS Vtable 输出固定为 34 个气压层；若这里保留
            # ERA5 的 38，会让 real.exe 因输入维度不一致而退出。
            "num_metgrid_levels": 34 if params.get("data_source") == "gfs" else int(params.get("num_metgrid_levels", 38) or 38),
            "mp_physics": int(params.get("mp_physics", 8) or 8),
            "cu_physics": int(params.get("cu_physics", 0) or 0),
            "ra_lw_physics": int(params.get("ra_lw_physics", 4) or 4),
            "ra_sw_physics": int(params.get("ra_sw_physics", 4) or 4),
            "bl_pbl_physics": int(params.get("bl_pbl_physics", 1) or 1),
            "sf_sfclay_physics": int(params.get("sf_sfclay_physics", 1) or 1),
            "sf_surface_physics": int(params.get("sf_surface_physics", 2) or 2),
            "sf_urban_physics": int(params.get("sf_urban_physics", 0) or 0),
            "num_soil_layers": int(params.get("num_soil_layers", 4) or 4),
            "num_land_cat": int(params.get("num_land_cat", 21) or 21),
            "radt": int(params.get("radt", 5) or 5),
        },
        "assimilation": {
            "scheme": params.get("assimilation_scheme", "off"),
            "params": ASSIMILATION_SCHEMES.get(params.get("assimilation_scheme", "off"), ASSIMILATION_SCHEMES["off"]),
        },
        "gfs_cache": {
            "mode": params.get("gfs_cache_mode", "global_cycle_fhour"),
            "gfs_cycle_date": params.get("gfs_cycle_date"),
            "gfs_cycle_hour": params.get("gfs_cycle_hour"),
            "gfs_forecast_hours": params.get("gfs_forecast_hours", []),
            "gfs_required_forecast_hours": params.get("gfs_required_forecast_hours", params.get("gfs_forecast_hours", [])),
            "gfs_prefetch_forecast_hours": params.get("gfs_prefetch_forecast_hours", []),
            "gfs_file_interval_hours": int(params.get("gfs_file_interval_hours", GFS_DEFAULT_FILE_INTERVAL_HOURS) or GFS_DEFAULT_FILE_INTERVAL_HOURS),
            "download_workers": int(params.get("gfs_download_workers", GFS_DOWNLOAD_WORKERS) or GFS_DOWNLOAD_WORKERS),
            "upload_workers": int(params.get("gfs_upload_workers", GFS_UPLOAD_WORKERS) or GFS_UPLOAD_WORKERS),
            "gfs_cycle_source": params.get("gfs_cycle_source", ""),
            "manifest": "manifest.json",
        },
        "output": {
            # task_id 在提交完成时已冻结；后续 GFS 可用性探测可能补充或
            # 调整 params，不能因此改变远端工作目录和结果目录名称。
            "task_tag": task_id,
        },
    }


def normalize_nested_grid_count(value, ratio):
    value = max(10, int(value or 10))
    ratio = max(1, int(ratio or 1))
    if ratio <= 1:
        return value
    lower = max(10, ((value - 1) // ratio) * ratio + 1)
    upper = max(10, (((value - 1) + ratio - 1) // ratio) * ratio + 1)
    return lower if (value - lower) <= (upper - value) else upper


def _filter_wrfout_files(wrfout_dir, domain_id, start_dt=None, end_dt=None):
    filtered = []
    root = Path(wrfout_dir)
    candidates = list(root.glob(f"wrfout_{domain_id}_*")) + list((root / domain_id).glob(f"wrfout_{domain_id}_*"))
    for f in sorted(candidates):
        try:
            ts = datetime.strptime(f.name[11:], "%Y-%m-%d_%H:%M:%S")
            if start_dt and end_dt and not (start_dt <= ts <= end_dt):
                continue
        except (ValueError, IndexError):
            pass
        filtered.append(str(f))
    return filtered


def _read_json(path):
    with open(path) as fh:
        return json.load(fh)


def _domain_bounds(polygons):
    pts = []
    for g in polygons:
        pts.extend(g.get("points", []))
    if not pts:
        return []
    min_lon = min(p[0] for p in pts)
    max_lon = max(p[0] for p in pts)
    min_lat = min(p[1] for p in pts)
    max_lat = max(p[1] for p in pts)
    return [[min_lon, min_lat], [max_lon, min_lat], [max_lon, max_lat], [min_lon, max_lat]]


def run_viz_export(viz_dir_name, start_dt=None, end_dt=None, wrfout_dir=None, ref_lat=None, ref_lon=None, params=None):
    """运行 wrfautosystemmap.py 导出可视化数据为 JSON。
    可指定 start_dt / end_dt (datetime) 来只处理时间范围内的文件。
    wrfout_dir — 指定 wrfout 数据目录，默认为 WRFOUT_DIR。
    ref_lat / ref_lon — 记录原始参数到 params.json。"""
    from wrfautosystemmap import WRFVisualizer

    if wrfout_dir is None:
        wrfout_dir = WRFOUT_DIR

    viz_dir = OUTPUT_DIR / "viz" / viz_dir_name
    os.makedirs(viz_dir, exist_ok=True)
    if params and int(params.get("max_dom", 1) or 1) > 1:
        domains_meta = []
        default_domain = f"d0{int(params.get('max_dom', 1)):d}"
        exported_any = False
        for domain_id in task_domain_levels(params):
            files = _filter_wrfout_files(wrfout_dir, domain_id, start_dt, end_dt)
            if not files:
                continue
            visualizer = WRFVisualizer()
            if not visualizer.process_multiple_files(files):
                continue
            domain_dir = viz_dir / domain_id
            result = visualizer.export_viz_data(str(domain_dir))
            if not result:
                continue
            meta = _read_json(domain_dir / "meta.json")
            polygons = _read_json(domain_dir / "polygons.json")
            domains_meta.append({
                "id": domain_id,
                "label": domain_id.upper(),
                "grid_count": len(polygons),
                "num_times": meta.get("num_times", 0),
                "center": meta.get("center", []),
                "bounds": _domain_bounds(polygons),
            })
            exported_any = True

        if not exported_any:
            raise RuntimeError("WRF 数据处理失败")

        if not any(d["id"] == default_domain for d in domains_meta):
            default_domain = domains_meta[-1]["id"]

        default_dir = viz_dir / default_domain
        for name in ["polygons.json", "variables.json"]:
            shutil.copyfile(default_dir / name, viz_dir / name)
        meta = _read_json(default_dir / "meta.json")
        meta["domains"] = domains_meta
        meta["available_domains"] = [d["id"] for d in domains_meta]
        meta["default_domain"] = default_domain
        meta["file_name"] = viz_dir_name
        meta["data_source"] = (params or {}).get("data_source", "")
        meta["max_dom"] = (params or {}).get("max_dom", len(domains_meta))
        with open(viz_dir / "meta.json", "w") as f:
            json.dump(meta, f, ensure_ascii=False)
    else:
        visualizer = WRFVisualizer()
        domain_id = "d01"
        files = _filter_wrfout_files(wrfout_dir, domain_id, start_dt, end_dt)
        if not files:
            files = _filter_wrfout_files(wrfout_dir, "d02", start_dt, end_dt)
            domain_id = "d02"
        if files:
            ok = visualizer.process_multiple_files(files)
        else:
            ok = visualizer.process_multiple_files(str(wrfout_dir))
        if not ok:
            raise RuntimeError("WRF 数据处理失败")

        result = visualizer.export_viz_data(str(viz_dir))
        if not result:
            raise RuntimeError("可视化数据导出失败")
        try:
            meta_path = viz_dir / "meta.json"
            meta = _read_json(meta_path)
            polygons = _read_json(viz_dir / "polygons.json")
            meta.setdefault("domains", [{
                "id": domain_id,
                "label": domain_id.upper(),
                "grid_count": len(polygons),
                "num_times": meta.get("num_times", 0),
                "center": meta.get("center", []),
                "bounds": _domain_bounds(polygons),
            }])
            meta.setdefault("available_domains", [domain_id])
            meta.setdefault("default_domain", domain_id)
            meta.setdefault("data_source", (params or {}).get("data_source", ""))
            meta.setdefault("max_dom", (params or {}).get("max_dom", 1))
            with open(meta_path, "w") as f:
                json.dump(meta, f, ensure_ascii=False)
        except Exception:
            pass

    # 保存原始参数到 params.json（供历史 API 还原）
    try:
        params = {
            "ref_lat": ref_lat,
            "ref_lon": ref_lon,
            "start": start_dt.strftime("%Y%m%d%H") if start_dt else "",
            "end": end_dt.strftime("%Y%m%d%H") if end_dt else "",
            "display_id": viz_dir_name,
            "data_source": (params or {}).get("data_source", ""),
            "max_dom": (params or {}).get("max_dom", ""),
        }
        with open(viz_dir / "params.json", "w") as fh:
            json.dump(params, fh)
    except Exception:
        pass

    return str(viz_dir)


def find_existing_viz(viz_id="default"):
    """检查可视化数据是否已存在"""
    viz_dir = OUTPUT_DIR / "viz" / viz_id
    required = ["polygons.json", "variables.json", "meta.json"]
    return all((viz_dir / f).exists() for f in required)


def find_viz_for_params(params):
    """检查是否已有对应参数的人读名可视化目录"""
    viz_name = wrfout_tag(params)
    return find_existing_viz(viz_name)


def wrfout_tag(params):
    """根据参数生成可读且可区分的任务/结果目录名。"""
    return task_display_id(params)


def wrfout_dir_for_params(params):
    """根据参数返回 wrfout 数据子目录"""
    return WRFOUT_DIR / wrfout_tag(params)


def task_result_dir(task, params):
    """返回任务提交时冻结的结果目录，兼容没有 display_id 的旧调用。"""
    return WRFOUT_DIR / (task.get("display_id") or task_display_id(params))


def local_wrfout_covers(params):
    """检查本地 wrfout 文件是否已覆盖请求的时间范围和区域（精确匹配）。
    返回 (covered: bool, viz_name: str)。"""
    from datetime import datetime, timedelta
    from netCDF4 import Dataset

    start = datetime(params["start_year"], params["start_month"],
                     params["start_day"], params["start_hour"])
    end = datetime(params["end_year"], params["end_month"],
                   params["end_day"], params["end_hour"])
    step = timedelta(hours=1)
    target_domain = f"d0{int(params.get('max_dom', 2) or 2)}"
    expected = []
    cur = start
    while cur <= end:
        expected.append(f"wrfout_{target_domain}_{cur.strftime('%Y-%m-%d_%H:%M:%S')}")
        cur += step

    if not expected:
        return False, ""

    tag = wrfout_tag(params)

    # 检查按日期+经纬度命名的子目录
    data_dir = wrfout_dir_for_params(params)
    for fname in expected:
        if not (data_dir / fname).exists():
            return False, tag

    try:
        first = data_dir / expected[0]
        ds = Dataset(str(first), "r")
        cen_lat = float(getattr(ds, "CEN_LAT"))
        cen_lon = float(getattr(ds, "CEN_LON"))
        ds.close()
        if abs(cen_lat - params["ref_lat"]) > 0.01 or abs(cen_lon - params["ref_lon"]) > 0.005:
            return False, tag
    except Exception:
        pass

    return True, tag


def _parse_wrfout_time(filename):
    """从 wrfout 文件名中解析时间"""
    m = re.search(r"(\d{4}-\d{2}-\d{2}_\d{2}:\d{2}:\d{2})", filename)
    if m:
        return datetime.strptime(m.group(1), "%Y-%m-%d_%H:%M:%S")
    return None


def find_local_coverage(params):
    """扫描本地所有 viz 和 wrfout 目录，检查是否有数据的时间范围包含请求的时间范围。
    返回 (source: str, viz_name: str)，source 为 "viz" / "wrfout"，无匹配返回 (None, None)。

    "包含"的含义：本地数据的起止时间必须完全覆盖请求的起止时间，且位置接近。"""
    request_start = datetime(params["start_year"], params["start_month"],
                             params["start_day"], params["start_hour"])
    request_end = datetime(params["end_year"], params["end_month"],
                           params["end_day"], params["end_hour"])
    request_lat = float(params["ref_lat"])
    request_lon = float(params["ref_lon"])

    # 1. 优先检查 viz 目录（已有可视化，无需重新生成）
    viz_base = OUTPUT_DIR / "viz"
    if viz_base.exists():
        for d in sorted(viz_base.iterdir(), reverse=True):
            if not d.is_dir() or d.name == "default":
                continue
            m = re.match(r"^(\d{8})_(\d{8})_lat([\d.]+)_lon([\d.-]+)$", d.name)
            if not m:
                continue
            s_str, e_str, lat_str, lon_str = m.groups()
            try:
                dir_start = datetime.strptime(s_str, "%Y%m%d")
                dir_end = datetime.strptime(e_str, "%Y%m%d").replace(hour=23)
                dir_lat = float(lat_str)
                dir_lon = float(lon_str)
            except ValueError:
                continue

            # 时间包含：目录起始 <= 请求起始 且 目录结束 >= 请求结束
            if dir_start <= request_start and dir_end >= request_end:
                if abs(dir_lat - request_lat) <= 0.05 and abs(dir_lon - request_lon) <= 0.05:
                    return "viz", d.name

    # 2. 检查 wrfout 目录（有原始文件，可生成 viz）
    if WRFOUT_DIR.exists():
        for d in sorted(WRFOUT_DIR.iterdir(), reverse=True):
            if not d.is_dir():
                continue
            m = re.match(r"^(\d{8})_(\d{8})_lat([\d.]+)_lon([\d.-]+)$", d.name)
            if not m:
                continue
            s_str, e_str, lat_str, lon_str = m.groups()
            try:
                dir_start = datetime.strptime(s_str, "%Y%m%d")
                dir_end = datetime.strptime(e_str, "%Y%m%d").replace(hour=23)
                dir_lat = float(lat_str)
                dir_lon = float(lon_str)
            except ValueError:
                continue

            if dir_start <= request_start and dir_end >= request_end:
                if abs(dir_lat - request_lat) <= 0.05 and abs(dir_lon - request_lon) <= 0.05:
                    # 进一步验证实际文件的时间范围
                    target_domain = f"d0{int(params.get('max_dom', 2) or 2)}"
                    wrfout_files = sorted(d.glob(f"wrfout_{target_domain}_*"))
                    if wrfout_files:
                        first_ts = _parse_wrfout_time(wrfout_files[0].name)
                        last_ts = _parse_wrfout_time(wrfout_files[-1].name)
                        if first_ts and last_ts:
                            if first_ts <= request_start and last_ts >= request_end:
                                return "wrfout", d.name

    return None, None


import base64 as b64


def terminal_base64_payload(data, line_length=76):
    """生成适合交互式 SSH 终端的 Base64 文本，避免单行超过 PTY 缓冲上限。"""
    if line_length < 4 or line_length % 4:
        raise ValueError("Base64 行长度必须是不小于 4 的 4 的倍数")
    encoded = b64.b64encode(data).decode("ascii")
    return "\n".join(encoded[i:i + line_length] for i in range(0, len(encoded), line_length)) + "\n"


# === HPC 异常类 ===


class HpcError(RuntimeError):
    """HPC 操作异常基类"""
    pass


class HpcConnectionError(HpcError):
    """SSH 连接或超算菜单导航失败"""
    pass


class HpcCommandError(HpcError):
    """远程命令返回非零退出码"""

    def __init__(self, message, exit_code=None, stdout=None):
        super().__init__(message)
        self.exit_code = exit_code
        self.stdout = stdout


class HpcTimeoutError(HpcError):
    """HPC 命令或传输超时"""
    pass


# === HpcSession 类 ===


class HpcSession:
    """可复用的超算 SSH 会话。

    一次连接，多次操作。自动处理密码认证和二级菜单导航。
    支持命令执行、文件上传/下载（base64 编码传输）。

    用法:
        with HpcSession(password, log_callback=cb) as hpc:
            hpc.put_file(Path("local.sh"), "~/remote.sh")
            hpc.execute("ls /tmp")
            hpc.get_file("~/output.nc", Path("/local/out.nc"))
    """

    HOST = "chaosuan"
    USER = "xjm_shaoyongjin"
    PWD_PROMPT = "(xjm_shaoyongjin@202.195.239.23) Password:"
    SHELL_PROMPTS = ["$", "#"]

    def __init__(self, password, *, log_callback=None, connect_timeout=30):
        self._password = password
        self._log_callback = log_callback
        self._connect_timeout = connect_timeout
        self._child = None

    # --- 生命周期 ---

    def connect(self):
        """建立 SSH 连接并导航二级菜单。成功后可通过 execute/put_file/get_file 操作。"""
        ssh_cmd = f"ssh -tt -o StrictHostKeyChecking=no -o HostKeyAlgorithms=+ssh-rsa {self.HOST}"
        self._child = pexpect.spawn(
            "/bin/bash", ["-c", ssh_cmd],
            timeout=self._connect_timeout, encoding="utf-8", codec_errors="replace",
        )
        try:
            idx = self._child.expect_exact(
                [self.PWD_PROMPT, pexpect.EOF, pexpect.TIMEOUT], timeout=30
            )
            if idx != 0:
                self._child.close()
                self._child = None
                raise HpcConnectionError("未收到密码提示")

            self._child.sendline(self._password)

            # 处理二级菜单: Select server → 2 (log02), Select account → 2 (self)
            idx = self._child.expect_exact(
                ["Select server:", "$", "#", pexpect.EOF, pexpect.TIMEOUT], timeout=15
            )
            if idx == 0:
                self._child.sendline("2")
                idx2 = self._child.expect_exact(
                    ["Select account:", "$", "#", pexpect.EOF, pexpect.TIMEOUT], timeout=10
                )
                if idx2 == 0:
                    self._child.sendline("2")
                    self._child.expect_exact(
                        ["$", "#", pexpect.EOF, pexpect.TIMEOUT], timeout=10
                    )

            self._log(f"  ✓ SSH 会话已建立 → {self.HOST}")
        except pexpect.TIMEOUT:
            self.close()
            raise HpcConnectionError("SSH 连接超时")
        except HpcError:
            raise
        except Exception as e:
            self.close()
            raise HpcConnectionError(str(e))

    def close(self):
        """关闭 SSH 会话。可安全重复调用。"""
        if self._child is not None:
            try:
                self._child.close()
            except Exception:
                pass
            self._child = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *args):
        self.close()
        return False

    @property
    def is_alive(self):
        """当前会话是否存活。"""
        if self._child is None:
            return False
        return not self._child.eof()

    # --- 命令执行 ---

    def execute(self, command, *, timeout=120, check_exit_code=False):
        """在超算上执行命令并返回结构化结果。

        Args:
            command: 要执行的 shell 命令。
            timeout: 命令超时秒数。
            check_exit_code: True 时，非零退出码将抛出 HpcCommandError。

        Returns:
            {"stdout": str, "stderr": "", "returncode": int}
        """
        if not self.is_alive:
            self._reconnect()

        marker = "___CMD_DONE_%s___" % uuid.uuid4().hex[:8]
        try:
            # 用 marker + _wait_prompt 建立干净缓冲区边界
            pre_marker = "___PRE_%s___" % uuid.uuid4().hex[:8]
            self._child.sendline(f"stty -echo; echo {pre_marker}")
            self._child.expect_exact([pre_marker, pexpect.EOF, pexpect.TIMEOUT], timeout=5)
            self._wait_prompt(timeout=5)  # 消费 pre_marker 后的提示符

            self._log(f"  $ {command[:120]}")

            # 包装命令以捕获真实退出码（stty -echo 已生效，命令不会回显）
            self._child.sendline(f"{{ {command}; }}; echo EC:$?; echo {marker}")
            self._child.expect_exact([marker, pexpect.EOF, pexpect.TIMEOUT], timeout=timeout)

            raw = self._child.before or ""

            # 提取退出码
            exit_code = 0
            ec_match = re.search(r"EC:(\d+)", raw)
            if ec_match:
                exit_code = int(ec_match.group(1))

            # 清理输出：移除退出码行，去除 shell 提示符残留
            out = re.sub(r"EC:\d+\s*", "", raw).strip()

            self._child.sendline("stty echo")

            if out:
                for line in out.splitlines()[:20]:
                    self._log(f"    {line}")

            if check_exit_code and exit_code != 0:
                raise HpcCommandError(
                    f"命令返回退出码 {exit_code}", exit_code=exit_code, stdout=out
                )

            return {"stdout": out, "stderr": "", "returncode": exit_code}
        except pexpect.TIMEOUT:
            self._restore_echo()
            raise HpcTimeoutError("命令执行超时")
        except HpcError:
            self._restore_echo()
            raise

    # --- 文件传输 ---

    def put_file(self, local_path, remote_path):
        """上传本地文件到超算（默认 base64 小块传输）。

        Returns:
            {"returncode": 0} 成功，{"returncode": 1, "stderr": msg} 失败。
        """
        local_path = Path(local_path)
        fname = local_path.name
        fsize = local_path.stat().st_size
        with open(local_path, "rb") as fh:
            data = fh.read()
        expected_sha256 = hashlib.sha256(data).hexdigest()

        self._log(f"  ↑ 上传 {fname} → {self.HOST}:{remote_path} ({fsize} bytes)")

        if not self.is_alive:
            self._reconnect()

        prep = self._prepare_remote_file(remote_path)
        if prep["returncode"] != 0:
            return prep

        self._log("  · 上传方式: base64")
        encoded = b64.b64encode(data).decode("ascii")
        return self._send_base64(encoded, remote_path, fname, fsize, expected_sha256)

    def put_large_file(self, local_path, remote_path, *, chunk_size=GFS_UPLOAD_CHUNK_SIZE, lock_owner=None):
        """通过当前 SSH 会话分块上传大文件，支持远端 .tmp 断点续传。"""
        local_path = Path(local_path)
        fname = local_path.name
        fsize = local_path.stat().st_size
        expected_sha256 = gfs_file_sha256(local_path)

        self._log(f"  ↑ 上传大文件 {fname} → {self.HOST}:{remote_path} ({fsize} bytes)")

        if not self.is_alive:
            self._reconnect()

        prep = self._prepare_remote_file(remote_path)
        if prep["returncode"] != 0:
            return prep

        q_remote = self._quote_remote_path(remote_path)
        remote_tmp = f"{remote_path}.tmp"
        q_tmp = self._quote_remote_path(remote_tmp)
        remote_lock = f"{remote_tmp}.lock"
        q_lock = self._quote_remote_path(remote_lock)
        q_heartbeat = self._quote_remote_path(f"{remote_lock}/heartbeat")
        lock_owner = lock_owner or f"{uuid.uuid4().hex[:12]}:{fname}"
        lock_acquired = False
        preserve_lock = False
        deadline = time.monotonic() + GFS_REMOTE_LOCK_WAIT_SECONDS
        wait_logged = False
        while time.monotonic() < deadline:
            lock_cmd = (
                f"if [ -d {q_lock} ]; then "
                f"owner=$(cat {q_lock}/owner 2>/dev/null || true); "
                f"if [ \"$owner\" = {shlex.quote(lock_owner)} ]; then touch {q_heartbeat}; echo LOCKED_RECLAIMED; "
                f"else last=$(stat -c %Y {q_heartbeat} 2>/dev/null || stat -c %Y {q_lock} 2>/dev/null || echo 0); "
                f"now=$(date +%s); "
                f"if [ $((now-last)) -gt {GFS_REMOTE_LOCK_STALE_SECONDS} ]; then rm -rf {q_lock}; echo STALE_CLEARED; fi; fi; "
                f"fi; "
                f"if mkdir {q_lock} 2>/dev/null; then "
                f"printf '%s\\n' {shlex.quote(lock_owner)} > {q_lock}/owner; touch {q_heartbeat}; echo LOCKED; "
                f"elif [ -d {q_lock} ]; then :; else echo BUSY; fi"
            )
            lock_result = self.execute(lock_cmd, timeout=30)
            lock_output = lock_result.get("stdout", "") or ""
            if "LOCKED" in lock_output:
                lock_acquired = True
                if "LOCKED_RECLAIMED" in lock_output:
                    self._log(f"  · 已接管本任务遗留上传锁: {fname}")
                break
            if "STALE_CLEARED" in lock_output:
                self._log(f"  · 已回收陈旧上传锁: {fname}")
            if not wait_logged:
                self._log(f"  · 等待其它任务上传同一 GFS 文件: {fname}")
                wait_logged = True
            time.sleep(2)
        if not lock_acquired:
            return {"returncode": 1, "stderr": f"等待远端文件锁超时: {fname}"}
        try:
            # 等待锁期间其它任务可能已经完成上传，必须重新检查正式文件。
            completed = self.execute(f"test -s {q_remote} && wc -c < {q_remote} && sha256sum {q_remote}", timeout=60)
            completed_raw = completed.get("stdout", "") or ""
            completed_size = re.search(r"(\d+)", completed_raw)
            completed_sha = re.search(r"\b([0-9a-fA-F]{64})\b", completed_raw)
            if (completed_size and completed_sha and int(completed_size.group(1)) == fsize
                    and completed_sha.group(1).lower() == expected_sha256):
                self._log(f"  ✓ {fname} 已由其它任务上传并校验通过")
                return {"returncode": 0, "stderr": "", "method": "remote-cache", "remote_size": fsize, "remote_sha256": expected_sha256}

            existing = self.execute(f"test -f {q_tmp} && wc -c < {q_tmp} || true", timeout=30)
            size_match = re.search(r"(\d+)", existing.get("stdout", "") or "")
            offset = int(size_match.group(1)) if size_match else 0
            if offset > fsize:
                self._log(f"  · 远端断点超长，重新上传: {fname} ({offset}/{fsize} bytes)")
                self.execute(f"rm -f {q_tmp}", timeout=30)
                offset = 0
            if offset == fsize:
                partial = self._verify_remote_file(remote_tmp, fname, fsize, expected_sha256)
                if partial["returncode"] == 0:
                    move = self.execute(f"mv {q_tmp} {q_remote}", timeout=120)
                    if move.get("returncode") == 0:
                        partial["method"] = "ssh-session-resumed"
                        return partial
                self._log(f"  · 远端同尺寸断点校验失败，重新上传: {fname}")
                self.execute(f"rm -f {q_tmp}", timeout=30)
                offset = 0
            if offset:
                self._log(f"  · 续传远端断点: {fname} ({offset}/{fsize} bytes)")
            total_chunks = max(1, ((fsize - offset) + chunk_size - 1) // chunk_size)
            self._log(f"  · 上传方式: ssh-session-chunked (块大小 {chunk_size // 1024} KiB)")
            prep_marker = "___LPUT_READY_%s___" % uuid.uuid4().hex[:8]
            self._child.sendline(f"stty -echo; test -f {q_tmp} || : > {q_tmp}; echo {prep_marker}")
            idx = self._child.expect_exact([prep_marker, pexpect.EOF, pexpect.TIMEOUT], timeout=30)
            if idx != 0:
                preserve_lock = True
                self.close()
                return {"returncode": 1, "stderr": "大文件上传准备失败", "retryable": True}
            try:
                self._wait_prompt(timeout=10)
            except pexpect.TIMEOUT:
                pass

            with open(local_path, "rb") as fh:
                fh.seek(offset)
                for i in range(total_chunks):
                    data = fh.read(chunk_size)
                    if not data:
                        break
                    encoded = terminal_base64_payload(data)
                    marker = "___LPUT_CHUNK_%s___" % uuid.uuid4().hex[:8]
                    delimiter = "B64_%s" % uuid.uuid4().hex
                    self._send_all(
                        f"base64 -d >> {q_tmp} <<'{delimiter}'\n"
                        f"{encoded}\n"
                        f"{delimiter}\n"
                        f"echo {marker}\n"
                    )
                    idx = self._child.expect_exact([marker, pexpect.EOF, pexpect.TIMEOUT], timeout=180)
                    if idx != 0:
                        preserve_lock = True
                        self._log(f"  ✗ 大文件 chunk {i + 1}/{total_chunks} 写入失败，保留远端断点")
                        # 远端 shell 可能仍在读取 here-document，不能继续向该 PTY 发送命令。
                        self.close()
                        return {"returncode": 1, "stderr": f"chunk {i + 1} 写入失败", "retryable": True}
                    try:
                        self._wait_prompt(timeout=10)
                    except pexpect.TIMEOUT:
                        pass
                    if i == 0 or i == total_chunks - 1 or (i + 1) % 5 == 0:
                        sent = min(fsize, offset + (i + 1) * chunk_size)
                        self._log(f"    chunk {i + 1}/{total_chunks} ({sent}/{fsize} bytes)")
                    self.execute(f"touch {q_heartbeat}", timeout=30)

            self._child.sendline("stty echo")
            verify = self._verify_remote_file(remote_tmp, fname, fsize, expected_sha256)
            if verify["returncode"] != 0:
                self._log(f"  ✗ {fname} 远端校验失败，保留远端断点")
                return verify

            move = self.execute(f"mv {q_tmp} {q_remote}", timeout=120)
            if move.get("returncode") != 0:
                return {"returncode": 1, "stderr": "远端临时文件替换失败"}
            verify["method"] = "ssh-session-chunked"
            self._log(f"  ✓ {fname} 传输完成 (ssh-session-chunked)")
            return verify
        except (pexpect.TIMEOUT, pexpect.EOF, HpcTimeoutError):
            preserve_lock = True
            self.close()
            self._log(f"  ✗ 大文件上传超时: {fname}")
            return {"returncode": 1, "stderr": "大文件上传超时", "retryable": True}
        except Exception as e:
            self._log(f"  ✗ 大文件上传异常: {fname}")
            return {"returncode": 1, "stderr": str(e)}
        finally:
            if lock_acquired and not preserve_lock and self.is_alive:
                try:
                    self.execute(f"rm -f {q_lock}/owner {q_heartbeat}; rmdir {q_lock} 2>/dev/null || true", timeout=30)
                except Exception as e:
                    self._log(f"  ! 上传锁释放失败: {fname} ({e})")

    def put_text_as_file(self, content, remote_path):
        """将 Python 字符串直接创建为超算上的文件（base64 编码）。

        Returns:
            {"returncode": 0} 成功，{"returncode": 1, "stderr": msg} 失败。
        """
        fname = Path(remote_path).name

        self._log(f"  ↑ 创建文件 → {self.HOST}:{remote_path} ({len(content)} chars)")

        if not self.is_alive:
            self._reconnect()

        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as fh:
            fh.write(content)
            temp_path = Path(fh.name)
        try:
            return self.put_file(temp_path, remote_path)
        finally:
            try:
                temp_path.unlink()
            except OSError:
                pass

    def get_file(self, remote_path, local_path):
        """从超算下载文件到本地（base64 解码）。

        Returns:
            {"returncode": 0} 成功，{"returncode": 1, "stderr": msg} 失败。
        """
        local_path = Path(local_path)
        fname = local_path.name

        self._log(f"  ↓ 下载 {self.HOST}:{remote_path} → {fname}")

        if not self.is_alive:
            self._reconnect()

        marker_start = "___B64_START_%s___" % uuid.uuid4().hex[:8]
        marker_end = "___B64_END_%s___" % uuid.uuid4().hex[:8]

        try:
            pre_marker = "___GPRE_%s___" % uuid.uuid4().hex[:8]
            self._child.sendline(f"stty -echo; echo {pre_marker}")
            self._child.expect_exact([pre_marker, pexpect.EOF, pexpect.TIMEOUT], timeout=5)
            self._wait_prompt(timeout=5)  # 消费 pre_marker 后的提示符

            self._child.sendline(
                f"echo {marker_start}; base64 {remote_path}; echo {marker_end}"
            )
            self._child.expect_exact(
                [marker_start, pexpect.EOF, pexpect.TIMEOUT], timeout=30
            )
            self._child.expect_exact(
                [marker_end, pexpect.EOF, pexpect.TIMEOUT], timeout=120
            )

            encoded = self._child.before or ""
            self._child.sendline("stty echo")

            encoded = re.sub(r"[\s]+", "", encoded)
            if not encoded:
                self._log("  ✗ 远程文件为空或不存在")
                return {"returncode": 1, "stderr": "远程文件为空"}

            try:
                data = b64.b64decode(encoded)
                local_path.parent.mkdir(parents=True, exist_ok=True)
                with open(local_path, "wb") as fh:
                    fh.write(data)
                self._log(f"  ✓ {fname} 下载完成 ({len(data)} bytes)")
                return {"returncode": 0, "stderr": ""}
            except Exception as e:
                self._log(f"  ✗ base64 解码失败: {e}")
                return {"returncode": 1, "stderr": str(e)}
        except pexpect.TIMEOUT:
            self._restore_echo()
            self._log("  ✗ 下载超时")
            return {"returncode": 1, "stderr": "下载超时"}

    # --- 内部方法 ---

    def _prepare_remote_file(self, remote_path):
        remote_parent = str(Path(remote_path).parent)
        try:
            result = self.execute(
                f"mkdir -p {remote_parent} && test -w {remote_parent}",
                timeout=30,
                check_exit_code=True,
            )
            return result
        except HpcError as e:
            self._log(f"  ✗ 远端目录不可写: {remote_parent}")
            return {"returncode": 1, "stderr": str(e)}

    def _quote_remote_path(self, path):
        path = str(path)
        if path.startswith("~/"):
            return "~/" + shlex.quote(path[2:])
        return shlex.quote(path)

    def _verify_remote_file(self, remote_path, fname, expected_size, expected_sha256):
        quoted = self._quote_remote_path(remote_path)
        result = self.execute(f"wc -c < {quoted}; sha256sum {quoted}", timeout=30)
        if result.get("returncode") != 0:
            return {"returncode": 1, "stderr": "远端文件校验命令失败"}
        raw = (result.get("stdout") or "").strip()
        size_match = re.search(r"(\d+)", raw)
        sha_match = re.search(r"\b([0-9a-fA-F]{64})\b", raw)
        remote_size = int(size_match.group(1)) if size_match else None
        remote_sha256 = sha_match.group(1).lower() if sha_match else ""
        if remote_size != int(expected_size):
            self._log(f"  ✗ 文件大小不一致: local={expected_size}, remote={remote_size}")
            return {
                "returncode": 1,
                "stderr": "文件大小不一致",
                "remote_size": remote_size,
                "remote_sha256": remote_sha256,
            }
        if remote_sha256 != expected_sha256:
            self._log(f"  ✗ SHA256 不一致: local={expected_sha256}, remote={remote_sha256 or '?'}")
            return {
                "returncode": 1,
                "stderr": "SHA256 不一致",
                "remote_size": remote_size,
                "remote_sha256": remote_sha256,
            }
        self._log(f"  ✓ {fname} 校验通过 (远程 {remote_size} bytes, sha256 {remote_sha256[:12]})")
        return {
            "returncode": 0,
            "stderr": "",
            "remote_size": remote_size,
            "remote_sha256": remote_sha256,
        }

    def _send_scp(self, local_path, remote_path, fname):
        """使用独立 scp 进程上传。失败时不抛出，交给 base64 兜底。"""
        cmd = [
            "scp",
            "-O",
            "-o", "StrictHostKeyChecking=no",
            "-o", "HostKeyAlgorithms=+ssh-rsa",
            str(local_path),
            f"{self.HOST}:{remote_path}",
        ]
        child = pexpect.spawn(
            cmd[0], cmd[1:],
            timeout=90, encoding="utf-8", codec_errors="replace",
        )
        output = []
        try:
            while True:
                idx = child.expect_exact(
                    [self.PWD_PROMPT, "password:", "Password:", "yes/no", pexpect.EOF, pexpect.TIMEOUT],
                    timeout=90,
                )
                output.append(child.before or "")
                if idx in (0, 1, 2):
                    child.sendline(self._password)
                elif idx == 3:
                    child.sendline("yes")
                elif idx == 4:
                    break
                else:
                    child.close(force=True)
                    self._log(f"  ✗ SCP 上传超时: {fname}")
                    return {"returncode": 1, "stderr": "SCP 上传超时"}
            child.close()
            if child.exitstatus == 0:
                self._log(f"  ✓ {fname} 传输完成 (scp)")
                return {"returncode": 0, "stderr": "", "method": "scp"}
            stderr = "".join(output).strip() or f"scp exit {child.exitstatus}"
            self._log(f"  ✗ SCP 上传失败: {fname}")
            return {"returncode": 1, "stderr": stderr}
        except pexpect.ExceptionPexpect as e:
            child.close(force=True)
            self._log(f"  ✗ SCP 上传异常: {fname}")
            return {"returncode": 1, "stderr": str(e)}

    def _send_base64(self, encoded, remote_path, fname, expected_size=None, expected_sha256=None):
        """逐块追加 base64 内容并在远端解码为文件。"""
        chunk_size = 1024
        chunks = [
            encoded[i : i + chunk_size]
            for i in range(0, len(encoded), chunk_size)
        ]
        remote_b64 = f"{remote_path}.b64"
        remote_tmp = f"{remote_path}.tmp"
        q_remote = self._quote_remote_path(remote_path)
        q_b64 = self._quote_remote_path(remote_b64)
        q_tmp = self._quote_remote_path(remote_tmp)

        try:
            prep_marker = "___PUT_READY_%s___" % uuid.uuid4().hex[:8]
            self._child.sendline(f"rm -f {q_b64} {q_tmp}; : > {q_b64}; echo {prep_marker}")
            idx = self._child.expect_exact([prep_marker, pexpect.EOF, pexpect.TIMEOUT], timeout=30)
            if idx != 0:
                self._log(f"  ✗ 上传准备失败: {fname}")
                return {"returncode": 1, "stderr": "上传准备失败"}
            try:
                self._wait_prompt(timeout=10)
            except pexpect.TIMEOUT:
                pass

            for i, chunk in enumerate(chunks):
                chunk_marker = "___CHUNK_%s___" % uuid.uuid4().hex[:8]
                self._child.sendline(f"printf %s {shlex.quote(chunk)} >> {q_b64}; echo {chunk_marker}")
                idx = self._child.expect_exact([chunk_marker, pexpect.EOF, pexpect.TIMEOUT], timeout=20)
                if idx != 0:
                    self._restore_echo()
                    self._log(f"  ✗ chunk {i + 1}/{len(chunks)} 写入失败")
                    return {"returncode": 1, "stderr": f"chunk {i + 1} 写入失败"}
                try:
                    self._wait_prompt(timeout=5)
                except pexpect.TIMEOUT:
                    pass
                if i == 0 or i == len(chunks) - 1 or (i + 1) % 5 == 0:
                    self._log(f"    chunk {i + 1}/{len(chunks)}")

            decode = self.execute(f"base64 -d {q_b64} > {q_tmp}", timeout=120)
            if decode.get("returncode") != 0:
                self._log(f"  ✗ 远端解码失败: {fname}")
                return {"returncode": 1, "stderr": "远端解码失败"}

            verify = self._verify_remote_file(remote_tmp, fname, expected_size, expected_sha256)
            if verify["returncode"] != 0:
                self.execute(f"rm -f {q_b64} {q_tmp}", timeout=30)
                return verify

            move = self.execute(f"mv {q_tmp} {q_remote} && rm -f {q_b64}", timeout=30)
            if move.get("returncode") != 0:
                return {"returncode": 1, "stderr": "远端临时文件替换失败"}
            verify["method"] = "base64"
            self._log(f"  ✓ {fname} 传输完成 (base64)")
            return verify
        except pexpect.TIMEOUT:
            self._log(f"  ✗ 上传超时: {fname}")
            return {"returncode": 1, "stderr": "上传超时"}

    def _wait_prompt(self, timeout=10):
        """等待 shell 提示符出现。返回 pexpect 匹配索引。"""
        return self._child.expect_exact(self.SHELL_PROMPTS, timeout=timeout)

    def _send_all(self, text, write_size=8192):
        """将完整文本写入 PTY；pexpect.send() 可能只写入部分字节。"""
        if not self.is_alive:
            raise HpcConnectionError("SSH 会话已断开")
        original_delay = self._child.delaybeforesend
        self._child.delaybeforesend = None
        try:
            offset = 0
            while offset < len(text):
                written = self._child.send(text[offset:offset + write_size])
                if not written:
                    raise HpcConnectionError("SSH PTY 写入中断")
                offset += written
        finally:
            self._child.delaybeforesend = original_delay

    def _reconnect(self, max_retries=3):
        """自动重连。SSH 断开时透明重建连接，最多重试 max_retries 次。"""
        for attempt in range(1, max_retries + 1):
            self._log(f"  ! SSH 连接断开，正在重连... ({attempt}/{max_retries})")
            self.close()
            try:
                self.connect()
                self._log("  ✓ 已重新连接")
                return
            except HpcConnectionError as e:
                if attempt == max_retries:
                    raise
                self._log(f"  ! 重连失败，{2 ** attempt} 秒后重试...")
                time.sleep(2 ** attempt)

    def _restore_echo(self):
        """安全恢复终端回显。"""
        try:
            self._child.sendline("stty echo")
        except Exception:
            pass

    def _log(self, msg):
        if self._log_callback:
            self._log_callback(msg)



# === 后台任务 ===

def params_to_dt_range(params):
    """从 params 字典中提取起止 datetime"""
    return (
        datetime(params["start_year"], params["start_month"], params["start_day"], params["start_hour"]),
        datetime(params["end_year"], params["end_month"], params["end_day"], params["end_hour"]),
    )


def time_sig(params):
    """根据时间范围生成稳定 hash，用作 viz 目录名"""
    import hashlib
    from datetime import timedelta
    s, e = params_to_dt_range(params)
    step = timedelta(hours=1)
    names = []
    cur = s
    while cur <= e:
        names.append(f"wrfout_d02_{cur.strftime('%Y-%m-%d_%H:%M:%S')}")
        cur += step
    return hashlib.md5("|".join(names).encode()).hexdigest()[:12]


def gfs_cycle_for_params(params):
    if params.get("gfs_cycle_date") and params.get("gfs_cycle_hour"):
        return str(params["gfs_cycle_date"]), f"{int(params['gfs_cycle_hour']):02d}"
    start = datetime(params["start_year"], params["start_month"], params["start_day"], params["start_hour"])
    cycle_hour = max(hour for hour in (0, 6, 12, 18) if start.hour >= hour)
    return start.strftime("%Y%m%d"), f"{cycle_hour:02d}"


def gfs_required_forecast_hours(params):
    if params.get("gfs_required_forecast_hours"):
        return [int(h) for h in params["gfs_required_forecast_hours"]]
    if params.get("gfs_forecast_hours"):
        return [int(h) for h in params["gfs_forecast_hours"]]
    start_dt, end_dt = params_to_dt_range(params)
    gfs_date, gfs_hour = gfs_cycle_for_params(params)
    cycle_dt = datetime.strptime(f"{gfs_date}{gfs_hour}", "%Y%m%d%H")
    start_fhour = max(0, int((start_dt - cycle_dt).total_seconds() // 3600))
    end_fhour = max(start_fhour, int((end_dt - cycle_dt).total_seconds() // 3600) + 6)
    start_fhour = (start_fhour // 3) * 3
    end_fhour = ((end_fhour + 2) // 3) * 3
    return list(range(start_fhour, end_fhour + 1, 3))


def gfs_forecast_hours_for_interval(interval_hours):
    interval = int(interval_hours or GFS_DEFAULT_FILE_INTERVAL_HOURS)
    if interval not in (1, 3, 6, 12, 24):
        raise ValueError("GFS 文件时间间隔仅支持 1/3/6/12/24 小时")
    return list(range(0, GFS_AUTO_HOURS + 1, interval))


def gfs_task_forecast_hours(params, cycle_dt=None):
    """计算覆盖用户模拟窗口的时效，并保留 6 小时边界缓冲。"""
    interval = int(params.get("gfs_file_interval_hours", GFS_DEFAULT_FILE_INTERVAL_HOURS) or GFS_DEFAULT_FILE_INTERVAL_HOURS)
    start_dt, end_dt = params_to_dt_range(params)
    cycle_dt = cycle_dt or latest_gfs_cycle_candidate()
    duration_hours = int((end_dt - start_dt).total_seconds() // 3600)
    if interval > duration_hours:
        raise ValueError(f"GFS 文件间隔 {interval} 小时不能大于模拟时长 {duration_hours} 小时")
    end_offset = int((end_dt - cycle_dt).total_seconds() // 3600)
    if end_offset % interval:
        raise ValueError(f"模拟结束时刻必须与 GFS {interval} 小时间隔对齐")
    start_offset = int((start_dt - cycle_dt).total_seconds() // 3600)
    first = (start_offset // interval) * interval
    last = ((end_offset + 6 + interval - 1) // interval) * interval
    if first < 0 or last > GFS_AUTO_HOURS:
        raise ValueError("模拟时段所需 GFS 预报时效超出所选 cycle 的 f072 预取范围")
    return list(range(first, last + 1, interval))


def gfs_cycle_for_simulation(params, now=None):
    """选择覆盖模拟开始时间的 cycle；历史任务取不晚于开始时间的最近 6 小时 cycle。"""
    start_dt, _ = params_to_dt_range(params)
    current_cycle = latest_gfs_cycle_candidate() if now is None else latest_gfs_cycle_candidate(now)
    if start_dt >= current_cycle:
        return current_cycle
    cycle_hour = (start_dt.hour // 6) * 6
    return start_dt.replace(hour=cycle_hour, minute=0, second=0, microsecond=0)


def gfs_file_name(gfs_hour, fhour):
    return f"gfs.t{gfs_hour}z.pgrb2.0p25.f{fhour:03d}"


def gfs_file_urls(gfs_date, gfs_hour, fname):
    return [
        f"https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod/gfs.{gfs_date}/{gfs_hour}/atmos/{fname}",
        f"https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/v16.3/gfs.{gfs_date}/{gfs_hour}/atmos/{fname}",
    ]


def gfs_cycle_candidates(params, lookback_hours=None):
    if params.get("gfs_cache_mode") == "auto_72h":
        cycle_date = str(params.get("gfs_auto_date") or params.get("gfs_cycle_date") or datetime.now(timezone.utc).strftime("%Y%m%d"))
        cycle_hour = str(params.get("gfs_cycle_hour", "00")).zfill(2)
        try:
            cycle_day = datetime.strptime(f"{cycle_date}{cycle_hour}", "%Y%m%d%H")
        except ValueError:
            cycle_day = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
        yield cycle_day.strftime("%Y%m%d"), f"{cycle_day.hour:02d}", cycle_day
        return
    start_dt, _ = params_to_dt_range(params)
    lookback_hours = GFS_AVAILABILITY_LOOKBACK_HOURS if lookback_hours is None else int(lookback_hours)
    first_hour = max(hour for hour in (0, 6, 12, 18) if start_dt.hour >= hour)
    candidate = start_dt.replace(hour=first_hour, minute=0, second=0, microsecond=0)
    stop = candidate - timedelta(hours=lookback_hours)
    while candidate >= stop:
        yield candidate.strftime("%Y%m%d"), f"{candidate.hour:02d}", candidate
        candidate -= timedelta(hours=6)


def gfs_url_available(url, timeout=15):
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "wrfautosystem/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return 200 <= response.status < 400


def download_gfs_file(url, tmp_path, timeout=120):
    """下载 GFS 文件；已有 .part 文件时优先用 HTTP Range 续传。"""
    tmp_path = Path(tmp_path)
    offset = tmp_path.stat().st_size if tmp_path.exists() else 0
    headers = {"User-Agent": "wrfautosystem/1.0"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        status = getattr(response, "status", None)
        if status is None:
            status = response.getcode()
        append = offset > 0 and status == 206
        if offset and not append:
            offset = 0
        with open(tmp_path, "ab" if append else "wb") as out:
            shutil.copyfileobj(response, out)
        content_range = response.headers.get("Content-Range", "")
        content_length = response.headers.get("Content-Length")
    total_match = re.search(r"/(\d+)$", content_range)
    if total_match:
        return int(total_match.group(1))
    return int(content_length) if content_length and not offset else None


def latest_gfs_cycle_candidate(now=None):
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def apply_gfs_auto_72h(params, cycle_dt=None, source="auto_today_candidate"):
    cycle_dt = cycle_dt or gfs_cycle_for_simulation(params)
    interval_hours = int(params.get("gfs_file_interval_hours", GFS_DEFAULT_FILE_INTERVAL_HOURS) or GFS_DEFAULT_FILE_INTERVAL_HOURS)
    prefetch_hours = gfs_forecast_hours_for_interval(interval_hours)
    required_hours = gfs_task_forecast_hours(params, cycle_dt)
    params.update({
        "gfs_cache_mode": "auto_72h",
        "gfs_cycle_date": cycle_dt.strftime("%Y%m%d"),
        "gfs_cycle_hour": f"{cycle_dt.hour:02d}",
        "gfs_auto_date": cycle_dt.strftime("%Y%m%d"),
        "gfs_file_interval_hours": interval_hours,
        "gfs_prefetch_forecast_hours": prefetch_hours,
        "gfs_required_forecast_hours": required_hours,
        # wrf.sh 与历史 task_config 仍使用该字段，但只包含当前任务所需文件。
        "gfs_forecast_hours": required_hours,
        "gfs_cycle_source": source,
        "gfs_download_workers": GFS_DOWNLOAD_WORKERS,
        "gfs_upload_workers": GFS_UPLOAD_WORKERS,
    })
    return params


def gfs_manifest_path(params):
    return gfs_local_cycle_dir(params) / "manifest.json"


def gfs_file_sha256(path):
    sha = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def validate_gfs_file(path, expected_size=None):
    path = Path(path)
    if not path.exists() or path.stat().st_size <= 0:
        raise RuntimeError(f"GFS 文件为空或不存在: {path.name}")
    size = path.stat().st_size
    if expected_size is not None and size != int(expected_size):
        raise RuntimeError(f"GFS 文件大小不完整: {path.name} ({size}/{expected_size} bytes)")
    with open(path, "rb") as fh:
        magic = fh.read(4)
    if magic != b"GRIB":
        raise RuntimeError(f"GFS 文件格式异常: {path.name} 不是 GRIB 数据")
    return {"size": size, "sha256": gfs_file_sha256(path)}


def load_gfs_manifest(path):
    path = Path(path)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def remote_gfs_manifest_entries(hpc, remote_dir, task):
    """读取远端缓存 manifest；不可用时返回空表，文件将走正常下载校验流程。"""
    manifest_path = f"{remote_dir}/manifest.json"
    quoted = _remote_shell_path(manifest_path)
    result = hpc.execute(f"test -s {quoted} && cat {quoted}", timeout=30)
    if result.get("returncode") != 0:
        _append_log(task, "[GFS] 远端 manifest 不存在，无法直接复用未校验文件")
        return {}
    try:
        manifest = json.loads(result.get("stdout", "") or "{}")
    except (TypeError, json.JSONDecodeError):
        _append_log(task, "[GFS] 远端 manifest 格式异常，将重新下载并校验")
        return {}
    return {
        item.get("name"): item
        for item in manifest.get("files", [])
        if isinstance(item, dict) and item.get("name") and item.get("size") and item.get("sha256")
    }


def remote_gfs_file_matches(hpc, remote_path, expected):
    """仅在远端 manifest 提供完整期望值时信任远端缓存文件。"""
    quoted = _remote_shell_path(remote_path)
    result = hpc.execute(f"test -s {quoted} && wc -c < {quoted} && sha256sum {quoted}", timeout=90)
    raw = result.get("stdout", "") or ""
    size_match = re.search(r"(\d+)", raw)
    sha_match = re.search(r"\b([0-9a-fA-F]{64})\b", raw)
    return bool(
        result.get("returncode") == 0
        and size_match and sha_match
        and int(size_match.group(1)) == int(expected["size"])
        and sha_match.group(1).lower() == str(expected["sha256"]).lower()
    )


def write_gfs_manifest(params, files_meta):
    manifest = {
        "mode": params.get("gfs_cache_mode", "auto_72h"),
        "cycle_date": params.get("gfs_cycle_date"),
        "cycle_hour": params.get("gfs_cycle_hour"),
        "forecast_hours": [int(h) for h in params.get("gfs_forecast_hours", [])],
        "files": files_meta,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    path = gfs_manifest_path(params)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return path, manifest


def cleanup_gfs_local_cache(params, local_files, task):
    """GFS 数据远端确认可用后删除本地缓存，避免大文件长期占用磁盘。"""
    cycle_dir = gfs_local_cycle_dir(params)
    removed = 0
    try:
        if cycle_dir.exists() and all(Path(path).resolve().is_relative_to(cycle_dir.resolve()) for path in local_files):
            shutil.rmtree(cycle_dir)
            removed = len(local_files)
            _append_log(task, f"[GFS] 本地缓存已删除: {cycle_dir}")
            return
    except Exception as e:
        _append_log(task, f"[GFS] 本地缓存目录删除失败，将尝试删除单文件: {e}")

    for path in local_files:
        try:
            path = Path(path)
            if path.exists():
                path.unlink()
                removed += 1
        except Exception as e:
            _append_log(task, f"[GFS] 本地文件删除失败: {Path(path).name} ({e})")
    manifest_path = gfs_manifest_path(params)
    try:
        if manifest_path.exists():
            manifest_path.unlink()
    except Exception as e:
        _append_log(task, f"[GFS] 本地 manifest 删除失败: {e}")
    _append_log(task, f"[GFS] 本地 GFS 数据已删除: {removed} 个文件")


def local_gfs_file_valid(local_path, manifest_entry=None):
    try:
        expected_size = manifest_entry.get("size") if manifest_entry else None
        meta = validate_gfs_file(local_path, expected_size)
        if manifest_entry and manifest_entry.get("sha256") and meta["sha256"] != manifest_entry["sha256"]:
            return False, meta
        return True, meta
    except Exception:
        return False, {}


def _set_gfs_pipeline_counts(task, total=None, downloaded=None, uploaded=None, verified=None):
    with tasks_lock:
        if total is not None:
            task["gfs_total_count"] = total
        if downloaded is not None:
            task["gfs_downloaded_count"] = downloaded
        if uploaded is not None:
            task["gfs_uploaded_count"] = uploaded
        if verified is not None:
            task["gfs_verified_count"] = verified
        total_count = task.get("gfs_total_count", total or 0)
        remote_reused = task.get("gfs_remote_reused_count", 0)
        task["progress_message"] = (
            f"GFS 远端复用 {remote_reused}/{total_count}, "
            f"下载 {task.get('gfs_downloaded_count', 0)}/{total_count}, "
            f"上传 {task.get('gfs_uploaded_count', 0)}/{total_count}, "
            f"远端校验 {task.get('gfs_verified_count', 0)}/{total_count}"
        )


def _prepare_single_gfs_file(params, task, cache_dir, gfs_hour, fhour, manifest_entries):
    fname = gfs_file_name(gfs_hour, fhour)
    local_path = cache_dir / fname
    valid, meta = local_gfs_file_valid(local_path, manifest_entries.get(fname))
    if valid:
        _append_log(task, f"[GFS] 复用本地缓存: {fname} ({meta['size']} bytes, sha256 {meta['sha256'][:12]})")
        return local_path, {"forecast_hour": int(fhour), "name": fname, **meta}

    urls = gfs_file_urls(params["gfs_cycle_date"], gfs_hour, fname)
    last_error = ""
    tmp_path = local_path.with_suffix(local_path.suffix + ".part")
    for url in urls:
        try:
            if tmp_path.exists():
                _append_log(task, f"[GFS] 续传本地断点: {fname} ({tmp_path.stat().st_size} bytes)")
            _append_log(task, f"[GFS] 下载: {fname}")
            expected_size = download_gfs_file(url, tmp_path)
            meta = validate_gfs_file(tmp_path, expected_size)
            tmp_path.replace(local_path)
            _append_log(task, f"[GFS] 下载校验通过: {fname} ({meta['size']} bytes, sha256 {meta['sha256'][:12]})")
            return local_path, {"forecast_hour": int(fhour), "name": fname, **meta}
        except Exception as e:
            last_error = str(e)
            _append_log(task, f"[GFS] 下载未完成，保留断点: {fname} ({last_error})")
    raise RuntimeError(f"GFS 文件下载失败: {fname} ({last_error})")


def select_available_gfs_cycle(params, task):
    for gfs_date, gfs_hour, cycle_dt in gfs_cycle_candidates(params):
        current_hours = params.get("gfs_prefetch_forecast_hours") or params.get("gfs_forecast_hours") or gfs_forecast_hours_for_interval(params.get("gfs_file_interval_hours", GFS_DEFAULT_FILE_INTERVAL_HOURS))
        probe_hour = max(int(h) for h in current_hours) if params.get("gfs_cache_mode") == "auto_72h" else 0
        probe_name = gfs_file_name(gfs_hour, probe_hour)
        last_error = ""
        for url in gfs_file_urls(gfs_date, gfs_hour, probe_name):
            try:
                if gfs_url_available(url):
                    if params.get("gfs_cache_mode") == "auto_72h":
                        apply_gfs_auto_72h(params, cycle_dt, source="auto_72h_utc00")
                        hours = params["gfs_prefetch_forecast_hours"]
                    else:
                        start_dt, end_dt = params_to_dt_range(params)
                        start_fhour = max(0, int((start_dt - cycle_dt).total_seconds() // 3600))
                        end_fhour = max(start_fhour, int((end_dt - cycle_dt).total_seconds() // 3600) + 6)
                        start_fhour = (start_fhour // 3) * 3
                        end_fhour = ((end_fhour + 2) // 3) * 3
                        hours = list(range(start_fhour, end_fhour + 1, 3))
                        params["gfs_cycle_date"] = gfs_date
                        params["gfs_cycle_hour"] = gfs_hour
                        params["gfs_forecast_hours"] = hours
                        params["gfs_cycle_source"] = "auto_latest_available"
                    _append_log(task, f"[GFS] 实际使用 GFS Cycle: {gfs_date}/{gfs_hour}Z")
                    _append_log(task, f"[GFS] Forecast hour 范围: f{hours[0]:03d} ~ f{hours[-1]:03d}")
                    return gfs_date, gfs_hour, hours
            except Exception as e:
                last_error = str(e)
        _append_log(task, f"[GFS] 当前 00Z 数据未完整发布: {gfs_date}/{gfs_hour}Z ({last_error})")
    if params.get("gfs_cache_mode") == "auto_72h":
        raise RuntimeError("当前 UTC 00Z GFS 数据未完整发布，请稍后重试")
    raise RuntimeError(f"未找到可用 GFS cycle，请稍后重试（已向前检查 {GFS_AVAILABILITY_LOOKBACK_HOURS} 小时）")


def gfs_local_cycle_dir(params):
    gfs_date, gfs_hour = gfs_cycle_for_params(params)
    return GFS_LOCAL_CACHE_DIR / f"{gfs_date}{gfs_hour}"


def gfs_remote_cycle_dir(params):
    gfs_date, gfs_hour = gfs_cycle_for_params(params)
    return f"~/Data/GFS/{gfs_date}{gfs_hour}"


def ensure_gfs_remote_cache_dir(hpc, remote_dir):
    """确认 GFS cycle 缓存路径是目录，绝不为恢复任务而删除同名远端文件。"""
    quoted = _remote_shell_path(remote_dir)
    if hpc.execute(f"test -d {quoted}", timeout=30).get("returncode") == 0:
        return
    if hpc.execute(f"test -e {quoted}", timeout=30).get("returncode") == 0:
        raise RuntimeError(
            f"GFS 远端缓存路径不是目录: {remote_dir}。"
            f"请在超算上检查 `ls -ld {remote_dir}`，将同名文件改名或删除后重试。"
        )
    hpc.execute(f"mkdir -p {quoted}", timeout=30, check_exit_code=True)


def remote_gfs_cache_covers_task(hpc, params, task):
    """检查超算缓存是否已完整、可校验地覆盖当前 GFS 任务。

    只信任 manifest 中声明的大小和 SHA256；无 manifest 或校验不匹配的
    文件视为不可用，随后才允许本机下载/上传流程介入。
    """
    remote_dir = gfs_remote_cycle_dir(params)
    required_hours = [int(hour) for hour in gfs_required_forecast_hours(params)]
    _update_task_stage(task, "data", log="正在检查超算 GFS 缓存...")
    _append_log(task, f"[GFS] 优先检查超算缓存: {remote_dir}")
    _set_gfs_pipeline_counts(task, total=len(required_hours), downloaded=0, uploaded=0, verified=0)
    manifest_entries = remote_gfs_manifest_entries(hpc, remote_dir, task)
    valid = 0
    missing = []
    for hour in required_hours:
        name = gfs_file_name(gfs_cycle_for_params(params)[1], hour)
        expected = manifest_entries.get(name)
        if expected and remote_gfs_file_matches(hpc, f"{remote_dir}/{name}", expected):
            valid += 1
            _append_log(task, f"[GFS] 超算缓存校验通过: {name}")
        else:
            missing.append(name)
    with tasks_lock:
        task["gfs_remote_reused_count"] = valid
    _set_gfs_pipeline_counts(task, verified=valid)
    if not missing:
        _append_log(task, f"[GFS] 超算缓存完整且校验通过: {valid}/{len(required_hours)}，跳过本机下载和上传")
        return True
    _append_log(task, f"[GFS] 超算缓存不完整或校验失败: {valid}/{len(required_hours)}，缺少 {len(missing)} 个文件")
    for name in missing[:6]:
        _append_log(task, f"[GFS] 待补充: {name}")
    return False


def ensure_gfs_local_cache(params, task):
    """在本地下载/复用完整 GFS 全球文件，供本机 WRF 直接读取。"""
    if params.get("gfs_cache_mode") == "auto_72h" or not params.get("gfs_cycle_date") or not params.get("gfs_forecast_hours"):
        select_available_gfs_cycle(params, task)
    gfs_date, gfs_hour = gfs_cycle_for_params(params)
    cache_dir = gfs_local_cycle_dir(params)
    cache_dir.mkdir(parents=True, exist_ok=True)
    files = []
    files_meta = []
    existing_manifest = load_gfs_manifest(gfs_manifest_path(params))
    manifest_entries = {
        item.get("name"): item
        for item in existing_manifest.get("files", [])
        if isinstance(item, dict) and item.get("name")
    }
    _append_log(task, f"[GFS] 本地缓存目录: {cache_dir}")
    _append_log(task, "[GFS] 本机模式：文件只保存在本地缓存，不执行超算上传")
    for fhour in gfs_required_forecast_hours(params):
        local_path, file_meta = _prepare_single_gfs_file(params, task, cache_dir, gfs_hour, fhour, manifest_entries)
        files.append(local_path)
        files_meta.append(file_meta)
    manifest_path, _manifest = write_gfs_manifest(params, files_meta)
    _append_log(task, f"[GFS] 本地 manifest 已生成: {manifest_path.name} ({len(files_meta)} 个文件)")
    _append_log(task, f"[GFS] 本机 GFS 数据准备完成: {len(files_meta)} 个文件")
    return files


def upload_gfs_files_to_hpc(params, task, password, hpc, forecast_hours=None, cleanup=True):
    """并行下载并通过独立 SSH 会话上传 GFS 预取文件。"""
    # 调用方已完成超算缓存预检并选择了可用 cycle；此处不得再次联网选择，
    # 否则会违背“先检查超算数据、再决定下载上传”的任务顺序。
    if not params.get("gfs_cycle_date") or not params.get("gfs_forecast_hours"):
        select_available_gfs_cycle(params, task)
    gfs_date, gfs_hour = gfs_cycle_for_params(params)
    cache_dir = gfs_local_cycle_dir(params)
    cache_dir.mkdir(parents=True, exist_ok=True)
    required_hours = gfs_required_forecast_hours(params)
    prefetch_hours = [int(h) for h in params.get("gfs_prefetch_forecast_hours", required_hours)]
    # 任务所需文件优先，剩余文件作为缓存预取。
    forecast_hours = list(dict.fromkeys(forecast_hours if forecast_hours is not None else required_hours + prefetch_hours))
    existing_manifest = load_gfs_manifest(gfs_manifest_path(params))
    manifest_entries = {
        item.get("name"): item
        for item in existing_manifest.get("files", [])
        if isinstance(item, dict) and item.get("name")
    }
    remote_dir_for_wrf = gfs_remote_cycle_dir(params)
    _append_log(task, f"[GFS] 本地缓存目录: {cache_dir}")
    _append_log(task, f"[GFS] 远端缓存目录: {remote_dir_for_wrf}")
    ensure_gfs_remote_cache_dir(hpc, remote_dir_for_wrf)
    total = len(forecast_hours)
    _set_gfs_pipeline_counts(task, total=total, downloaded=0, uploaded=0, verified=0)
    with tasks_lock:
        task["gfs_required_total_count"] = len(required_hours)
        task["gfs_prefetch_total_count"] = len(forecast_hours)
    remote_manifest_entries = remote_gfs_manifest_entries(hpc, remote_dir_for_wrf, task)
    pending_hours = []
    remote_files_meta = []
    for fhour in forecast_hours:
        fname = gfs_file_name(gfs_hour, fhour)
        expected = remote_manifest_entries.get(fname)
        remote_path = f"{remote_dir_for_wrf}/{fname}"
        if expected and remote_gfs_file_matches(hpc, remote_path, expected):
            remote_files_meta.append(expected)
            _append_log(task, f"[GFS] 远端缓存命中并校验通过，跳过下载: {fname}")
        else:
            pending_hours.append(fhour)
    remote_reused = len(remote_files_meta)
    with tasks_lock:
        task["gfs_remote_reused_count"] = remote_reused
    _set_gfs_pipeline_counts(task, verified=remote_reused)
    if remote_reused:
        _append_log(task, f"[GFS] 远端缓存预检完成: 命中 {remote_reused}/{total} 个文件")

    local_files = []
    files_meta = list(remote_files_meta)
    uploaded = 0
    verified = remote_reused

    download_workers = int(params.get("gfs_download_workers", GFS_DOWNLOAD_WORKERS) or GFS_DOWNLOAD_WORKERS)
    upload_workers = int(params.get("gfs_upload_workers", GFS_UPLOAD_WORKERS) or GFS_UPLOAD_WORKERS)
    download_workers = max(1, min(GFS_DOWNLOAD_WORKERS, download_workers))
    upload_workers = max(1, min(GFS_UPLOAD_WORKERS, upload_workers))
    _append_log(task, f"[GFS] 并发配置: 下载 {download_workers} 线程，上传 {upload_workers} 个 SSH 会话")
    counters_lock = threading.Lock()

    def download_one(fhour):
        path, meta = _prepare_single_gfs_file(params, task, cache_dir, gfs_hour, fhour, manifest_entries)
        with counters_lock:
            downloaded_now = task.get("gfs_downloaded_count", 0) + 1
            _set_gfs_pipeline_counts(task, downloaded=downloaded_now)
        return path, meta

    def upload_one(path, expected):
        # 每次重试都新建会话；受损 PTY 不能再接收命令，只能关闭后续传。
        owns_session = isinstance(hpc, HpcSession)
        attempts = GFS_UPLOAD_MAX_ATTEMPTS if owns_session else 1
        lock_owner = f"gfs-{task.get('id', uuid.uuid4().hex[:12])}:{path.name}"
        last_error = ""
        chunk_size = GFS_UPLOAD_CHUNK_SIZE
        for attempt in range(1, attempts + 1):
            session = hpc
            try:
                if owns_session:
                    session = HpcSession(password, log_callback=make_log_callback(task))
                    session.connect()
                remote_path = f"{remote_dir_for_wrf}/{path.name}"
                check = session.execute(f"test -s {remote_path} && wc -c < {remote_path} && sha256sum {remote_path}", timeout=60)
                raw = check.get("stdout", "") or ""
                size_match = re.search(r"(\d+)", raw)
                sha_match = re.search(r"\b([0-9a-fA-F]{64})\b", raw)
                remote_size = int(size_match.group(1)) if size_match else 0
                remote_sha = sha_match.group(1).lower() if sha_match else ""
                if remote_size == int(expected["size"]) and remote_sha == expected["sha256"]:
                    _append_log(task, f"[GFS] 远端已存在且校验通过，跳过上传: {path.name}")
                    return path, expected
                if owns_session:
                    result = session.put_large_file(path, remote_path, chunk_size=chunk_size, lock_owner=lock_owner)
                else:
                    result = session.put_large_file(path, remote_path)
                if result["returncode"] == 0:
                    return path, expected
                last_error = result.get("stderr", "上传失败")
                if not result.get("retryable"):
                    break
            except (HpcConnectionError, HpcTimeoutError, pexpect.ExceptionPexpect) as e:
                last_error = str(e)
            finally:
                if owns_session:
                    session.close()
            if attempt < attempts:
                next_chunk_size = max(GFS_UPLOAD_MIN_CHUNK_SIZE, chunk_size // 4)
                _append_log(
                    task,
                    f"[GFS] 上传中断，准备从远端断点重试 {path.name} "
                    f"({attempt + 1}/{attempts}，块大小 {next_chunk_size // 1024} KiB)",
                )
                chunk_size = next_chunk_size
                time.sleep(min(5, attempt))
        raise RuntimeError(f"GFS 大文件上传失败: {path.name} ({last_error[-300:]})")

    with ThreadPoolExecutor(max_workers=download_workers, thread_name_prefix="gfs-download") as download_pool, \
         ThreadPoolExecutor(max_workers=upload_workers if isinstance(hpc, HpcSession) else 1, thread_name_prefix="gfs-upload") as upload_pool:
        download_futures = [download_pool.submit(download_one, fhour) for fhour in pending_hours]
        upload_futures = []
        for future in as_completed(download_futures):
            path, expected = future.result()
            upload_futures.append(upload_pool.submit(upload_one, path, expected))
        for future in as_completed(upload_futures):
            path, expected = future.result()
            local_files.append(path)
            files_meta.append(expected)
            with counters_lock:
                uploaded += 1
                verified += 1
                _set_gfs_pipeline_counts(task, uploaded=uploaded, verified=verified)
            try:
                if path.exists():
                    path.unlink()
                    _append_log(task, f"[GFS] 本地文件已删除: {path.name}")
            except Exception as e:
                _append_log(task, f"[GFS] 本地文件删除失败: {path.name} ({e})")

    if len(files_meta) != total:
        raise RuntimeError(f"GFS pipeline 未完成: {len(files_meta)}/{total}")

    merged_meta = {item.get("name"): item for item in remote_manifest_entries.values() if item.get("name")}
    merged_meta.update({item.get("name"): item for item in manifest_entries.values() if item.get("name")})
    merged_meta.update({item["name"]: item for item in files_meta})
    manifest_path, _manifest = write_gfs_manifest(params, list(merged_meta.values()))
    manifest_result = hpc.put_text_as_file(manifest_path.read_text(encoding="utf-8"), f"{remote_dir_for_wrf}/manifest.json")
    if manifest_result["returncode"] != 0:
        raise RuntimeError(f"GFS manifest 上传失败: {manifest_result['stderr'][-300:]}")
    _append_log(task, "[GFS] manifest.json 已上传到远端缓存目录")
    _append_log(task, f"[GFS] 流水线下载上传完成并通过校验: {verified}/{total} 个文件")
    if cleanup:
        cleanup_gfs_local_cache(params, local_files, task)
    return files_meta


def run_task(task_id, params, password=None):
    """执行任务的完整流程"""
    task = tasks[task_id]
    def _run():
        try:
            _execute_task(task_id, params, password)
        except Exception as e:
            _append_log(task, f"[错误] {e}", source="diagnostic")
            with tasks_lock:
                tasks[task_id]["status"] = "error"
                tasks[task_id]["error"] = str(e)
    t = threading.Thread(target=_run, daemon=True)
    t.start()


def _execute_local_task(task, params):
    """在 macOS 本机运行 wrf.sh，并复用既有可视化与任务日志机制。"""
    if not WRF_LOCAL_GFS_SH.is_file():
        raise RuntimeError(f"未找到本地 GFS 运行脚本: {WRF_LOCAL_GFS_SH}")

    # 本机路径只下载和校验 GFS 缓存，不会调用任何超算上传逻辑。
    if params.get("data_source", "era5") == "gfs":
        _update_task_stage(task, "data", log="正在下载并校验本机 GFS 数据...")
        ensure_gfs_local_cache(params, task)
        with tasks_lock:
            task["params"] = params
            task["params_summary"] = task_params_summary(params)

    task_tag = task.get("display_id") or task_display_id(params)
    work_dir = WRF_LOCAL_WORK_DIR
    config_dir = work_dir / "task_configs"
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / f"{task_tag}.json"
    config_path.write_text(json.dumps({
        **params,
        "display_id": task_tag,
        "output": {"task_tag": task_tag},
        "time_range": {
            "start_year": params["start_year"], "start_month": params["start_month"],
            "start_day": params["start_day"], "start_hour": params["start_hour"],
            "end_year": params["end_year"], "end_month": params["end_month"],
            "end_day": params["end_day"], "end_hour": params["end_hour"],
        },
        "center": {"lat": params["ref_lat"], "lon": params["ref_lon"]},
        "domains": [
            {key: params.get(f"{key}_d0{level}") for key in ("dx", "dy", "e_we", "e_sn", "i_parent_start", "j_parent_start")}
            for level in range(1, int(params.get("max_dom", 1)) + 1)
        ],
        "physics": {key: params.get(key) for key in PHYSICS_PRESETS["默认通用"]},
        "gfs_cache": {
            "cycle_date": params.get("gfs_cycle_date"), "cycle_hour": params.get("gfs_cycle_hour"),
            "forecast_hours": params.get("gfs_forecast_hours"),
            "gfs_file_interval_hours": params.get("gfs_file_interval_hours"),
        },
        "assimilation": {"scheme": params.get("assimilation_scheme", "off"), "params": params.get("assimilation_params", {})},
    }, ensure_ascii=False), encoding="utf-8")

    env = os.environ.copy()
    env.update({
        "WRF_RUNTIME": "macos",
        "WRF_NONINTERACTIVE": "true",
        "WRF_TASK_CONFIG": str(config_path),
        "WRF_TASK_TAG": task_tag,
        "WORK_DIR": str(work_dir),
        "WRF_GFS_CACHE_ROOT": str(GFS_LOCAL_CACHE_DIR),
        # Apple Silicon 本机默认保留部分核心给系统与 Web 服务；可用环境变量覆盖。
        "WRF_MPI_PROCESSES": env.get("WRF_MPI_PROCESSES", "4"),
        "WRF_GEOG_DATA_RES": env.get("WRF_GEOG_DATA_RES", "lowres"),
    })
    with tasks_lock:
        task["runtime_details"] = {
            "runtime": "macos",
            "data_source": "gfs",
            "geog_data_res": env["WRF_GEOG_DATA_RES"],
            "mpi_requested": env["WRF_MPI_PROCESSES"],
        }
    _update_task_stage(task, "prepare", log="正在使用本机 macOS WRF 环境...")
    _append_log(task, f"[本机] 工作目录: {work_dir}")
    _append_log(task, "[本机] GFS 直接由本机缓存供 WPS 使用；无上传步骤")
    _append_log(task, f"[本机] 启动 GFS 专用入口: bash {WRF_LOCAL_GFS_SH.name}")
    process = subprocess.Popen(
        ["bash", str(WRF_LOCAL_GFS_SH)], cwd=BASE_DIR, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0,
        start_new_session=True,
    )
    returncode = _stream_local_process(task, process)
    if returncode != 0:
        raise RuntimeError(f"本机 WRF 运行失败（退出码 {process.returncode}），请查看任务日志")

    run_dir = work_dir / f"WRF_{task_tag}" / "run"
    _update_task_stage(task, "download", log="本机 WRF 已完成，正在校验并归档输出...")
    _append_log(task, "[本机] WRF 已完成，开始校验 run 目录中的 wrfout 输出")
    source_outputs = _validate_wrfout_outputs(params, run_dir)
    if not any(source_outputs.values()):
        raise RuntimeError(f"本机 WRF 未生成输出文件: {run_dir}")
    target_dir = task_result_dir(task, params)
    target_dir.mkdir(parents=True, exist_ok=True)
    _update_task_stage(task, "download", log="正在归档本机 WRF 输出...")
    copied = 0
    for files in source_outputs.values():
        for output in files:
            shutil.copy2(output, target_dir / output.name)
            copied += 1
    _append_log(task, f"[本机] 已归档 {copied} 个 wrfout 文件到 {target_dir}")
    _finalize_task_outputs(task, params, target_dir, "macos")


def _stream_local_process(task, process, eof_grace_seconds=2.0):
    """实时转发本机脚本日志，并防止遗留子进程占用 stdout 阻断收尾。"""
    stdout = process.stdout
    if stdout is None:
        return process.wait()

    selector = selectors.DefaultSelector()
    selector.register(stdout, selectors.EVENT_READ)
    done_marker_seen = False
    eof_received = False
    last_output_at = time.monotonic()
    pending = b""

    def handle_line(raw_line):
        nonlocal done_marker_seen, last_output_at
        line = raw_line.decode("utf-8", errors="replace").rstrip("\r")
        last_output_at = time.monotonic()
        if line.startswith("[stage-status] "):
            try:
                stage_data = json.loads(line[len("[stage-status] "):])
                _apply_runtime_stage(task, stage_data)
                if stage_data.get("stage") == "done" and stage_data.get("status") == "done":
                    done_marker_seen = True
                    _append_log(task, "[本机] 模型脚本已完成，正在关闭日志流并准备归档")
            except (ValueError, TypeError):
                _append_log(task, f"[诊断] 无法解析本机阶段记录: {line}", source="diagnostic")
        _append_log(task, line)

    try:
        while True:
            events = selector.select(timeout=0.5)
            if events:
                chunk = os.read(stdout.fileno(), 65536)
                if not chunk:
                    eof_received = True
                    if pending:
                        handle_line(pending)
                    break
                pending += chunk
                while b"\n" in pending:
                    raw_line, pending = pending.split(b"\n", 1)
                    handle_line(raw_line)
                continue

            returncode = process.poll()
            if returncode is None:
                continue
            # 正常脚本在这里很快收到 EOF。若后台日志进程继承了 stdout，
            # 父脚本退出后管道仍不会关闭；短暂排空后主动继续后续收尾。
            grace = eof_grace_seconds if done_marker_seen else max(10.0, eof_grace_seconds)
            if time.monotonic() - last_output_at >= grace:
                _append_log(task, "[诊断] 主脚本已退出但日志管道仍未关闭，已结束遗留日志跟随进程", source="diagnostic")
                break
    finally:
        try:
            selector.unregister(stdout)
        except Exception:
            pass
        selector.close()
        if not eof_received and process.poll() is not None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        stdout.close()

    try:
        return process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        return process.wait(timeout=5)


def _execute_task(task_id, params, password):
    """实际执行逻辑"""
    task = tasks[task_id]

    # Step 0: 检查是否为默认参数（快速路径）
    is_default = params_equal(params, DEFAULT_PARAMS)

    if is_default and find_existing_viz():
        _update_step(task, 0, "prepare")
        task["viz_url"] = "/visualize/default"
        _finish_task(task)
        return

    _update_step(task, 0, "prepare")

    # 检查本地 wrfout 是否已覆盖请求的时间范围和区域
    covered, viz_name = local_wrfout_covers(params)
    if covered:
        if find_existing_viz(viz_name):
            task["viz_url"] = f"/visualize/{viz_name}"
            _finish_task(task)
            return
        _update_step(task, 4, "viz")
        start_dt, end_dt = params_to_dt_range(params)
        run_viz_export(viz_name, start_dt=start_dt, end_dt=end_dt,
                       wrfout_dir=wrfout_dir_for_params(params),
                       ref_lat=params['ref_lat'], ref_lon=params['ref_lon'], params=params)
        _append_log(task, f"[结果] WRF 原始输出已保留: {wrfout_dir_for_params(params)}")
        task["viz_url"] = f"/visualize/{viz_name}"
        _finish_task(task)
        return

    # 检查本地 viz 或 wrfout 目录是否有时间包含关系的数据
    cov_source, cov_name = find_local_coverage(params)
    if cov_source == "viz":
        _append_log(task, f"[本地命中] 已有可视化 {cov_name} 覆盖请求时间段，直接复用")
        task["viz_url"] = f"/visualize/{cov_name}"
        _finish_task(task)
        return
    elif cov_source == "wrfout":
        _append_log(task, f"[本地命中] 发现 wrfout {cov_name} 覆盖请求时间段，生成可视化...")
        _update_step(task, 4, "viz")
        start_dt, end_dt = params_to_dt_range(params)
        wrfout_d = WRFOUT_DIR / cov_name
        run_viz_export(cov_name, start_dt=start_dt, end_dt=end_dt,
                       wrfout_dir=str(wrfout_d),
                       ref_lat=params['ref_lat'], ref_lon=params['ref_lon'], params=params)
        _append_log(task, f"[结果] WRF 原始输出已保留: {wrfout_d}")
        task["viz_url"] = f"/visualize/{cov_name}"
        _finish_task(task)
        return

    if params.get("execution_mode") == "local":
        _execute_local_task(task, params)
        return

    # 需要超算，等待密码
    if not password:
        _update_step(task, 0, "prepare", log="等待用户输入超算密码...")
        waited_for_pwd = 0
        for _ in range(300):  # 最多等 5 分钟
            time.sleep(1)
            waited_for_pwd += 1
            if waited_for_pwd % 10 == 0:  # 每 10 秒更新一次状态
                _update_step(task, 0, "prepare",
                             log=f"等待密码中... ({waited_for_pwd // 60}分{waited_for_pwd % 60}秒)")
            with tasks_lock:
                pwd = tasks[task_id].get("password")
            if pwd:
                password = pwd
                break
        else:
            raise RuntimeError("等待超算密码超时（5分钟）")
        _update_step(task, 0, "prepare", log="密码已接收，正在连接超算...")
        _append_log(task, "[系统] 密码已接收，正在连接超算 " + HPC_HOST + "...")

    # 创建日志回调并建立可复用的 SSH 会话
    log_cb = make_log_callback(task)
    hpc = HpcSession(password, log_callback=log_cb)

    try:
        hpc_data_source = str(params.get("data_source", "era5")).lower()
        hpc_runner = WRF_HPC_GFS_SH if hpc_data_source == "gfs" else WRF_HPC_ERA5_SH
        if not hpc_runner.is_file():
            raise RuntimeError(f"未找到超算 {hpc_data_source.upper()} 运行脚本: {hpc_runner}")
        with tasks_lock:
            task["runtime_details"] = {"runtime": "hpc", "data_source": hpc_data_source, "host": HPC_HOST}
        _update_task_stage(task, "prepare", log="正在连接超算 " + HPC_HOST + "...")
        _append_log(task, f"[系统] 连接超算 {HPC_HOST} 中...")
        hpc.connect()

        if hpc_data_source == "gfs":
            # 先验证远端缓存。只有当前任务需要的时次不完整时，才联网下载并上传。
            if not remote_gfs_cache_covers_task(hpc, params, task):
                _append_log(task, "[GFS] 超算缓存不能覆盖任务，开始本机下载并上传缺失数据...")
                select_available_gfs_cycle(params, task)
                # 网络选择可改变 cycle；必须再次优先检查新 cycle 的超算缓存。
                if not remote_gfs_cache_covers_task(hpc, params, task):
                    upload_gfs_files_to_hpc(params, task, password, hpc)
                else:
                    _append_log(task, "[GFS] 可用 cycle 已在超算缓存中，跳过下载和上传")
            with tasks_lock:
                task.setdefault("runtime_details", {}).update({
                    "gfs_cycle": f"{params.get('gfs_cycle_date')}/{params.get('gfs_cycle_hour')}Z",
                    "gfs_remote_cache": gfs_remote_cycle_dir(params),
                })

        source_label = hpc_data_source.upper()
        _update_task_stage(task, "prepare", log=f"传输超算 {source_label} 运行脚本...")
        _append_log(task, f"[系统] 传输 {source_label} 运行脚本 → {HPC_HOST}:{HPC_REMOTE_DIR}/")
        result = hpc.put_file(WRF_CORE_SH, f"{HPC_REMOTE_DIR}/wrf.sh")
        if result["returncode"] != 0:
            _append_log(task, f"[错误] 传输 wrf.sh 失败")
            raise RuntimeError(f"传输 wrf.sh 失败: {result['stderr'][-300:]}")
        result = hpc.put_file(hpc_runner, f"{HPC_REMOTE_DIR}/{hpc_runner.name}")
        if result["returncode"] != 0:
            _append_log(task, f"[错误] 传输 {source_label} 专用入口失败")
            raise RuntimeError(f"传输 {source_label} 专用入口失败: {result['stderr'][-300:]}")
        task["upload_method"] = result.get("method", "")
        if result.get("remote_sha256"):
            _append_log(task, f"[系统] wrf.sh 远端 SHA256: {result['remote_sha256']}")
        _verify_remote_shell_script(hpc, task, f"{HPC_REMOTE_DIR}/{hpc_runner.name}", hpc_runner.name)
        _append_log(task, f"[成功] {source_label} 专用运行脚本传输完成")
        _update_task_stage(task, "prepare", log="脚本传输完成")

        # 在超算上执行 wrf.sh（非交互模式）
        _update_task_stage(task, "prepare", log="正在提交 WRF 模拟任务...")
        tag = task.get("display_id") or task_id
        task_config = build_task_config(task_id, params)
        config_path = f"{HPC_REMOTE_DIR}/task_config_{tag}.json"
        config_json = json.dumps(task_config, ensure_ascii=False, indent=2)
        _append_log(task, f"[系统] 上传任务配置 task_config.json")
        cfg_result = hpc.put_text_as_file(config_json, config_path)
        if cfg_result["returncode"] != 0:
            _append_log(task, "[错误] 传输 task_config.json 失败")
            raise RuntimeError(f"传输 task_config.json 失败: {cfg_result['stderr'][-300:]}")

        gfs_start_env = ""
        if hpc_data_source == "gfs":
            hours = " ".join(f"{int(hour):03d}" for hour in params.get("gfs_forecast_hours", []))
            gfs_start_env = (
                "export WRF_GFS_CACHE_ROOT=~/Data/GFS\n"
                f"export WRF_GFS_DATE={params.get('gfs_cycle_date', '')}\n"
                f"export WRF_GFS_HOUR={params.get('gfs_cycle_hour', '')}\n"
                f"export WRF_GFS_FORECAST_HOURS='{hours}'\n"
                f"export WRF_GFS_FILE_INTERVAL_HOURS={params.get('gfs_file_interval_hours', GFS_DEFAULT_FILE_INTERVAL_HOURS)}\n"
            )
        start_script = (
            f"#!/bin/bash\n"
            f"cd {HPC_REMOTE_DIR}\n"
            f"export WRF_NONINTERACTIVE=true\n"
            f"export WRF_TASK_CONFIG={config_path}\n"
            f"export WRF_TASK_TAG={tag}\n"
            f"export WRF_START_YEAR={params['start_year']}\n"
            f"export WRF_START_MONTH={params['start_month']:02d}\n"
            f"export WRF_START_DAY={params['start_day']:02d}\n"
            f"export WRF_START_HOUR={params['start_hour']:02d}\n"
            f"export WRF_END_YEAR={params['end_year']}\n"
            f"export WRF_END_MONTH={params['end_month']:02d}\n"
            f"export WRF_END_DAY={params['end_day']:02d}\n"
            f"export WRF_END_HOUR={params['end_hour']:02d}\n"
            f"export WRF_REF_LAT={params['ref_lat']}\n"
            f"export WRF_REF_LON={params['ref_lon']}\n"
            f"export WRF_DATA_SOURCE={hpc_data_source}\n"
            f"{gfs_start_env}"
            f"export WRF_ASSIMILATION_SCHEME={params.get('assimilation_scheme', 'off')}\n"
            f"export WRF_NUM_METGRID_LEVELS={params.get('num_metgrid_levels', 38)}\n"
            f"export WRF_MP_PHYSICS={params.get('mp_physics', 8)}\n"
            f"export WRF_CU_PHYSICS={params.get('cu_physics', 0)}\n"
            f"export WRF_RA_LW_PHYSICS={params.get('ra_lw_physics', 4)}\n"
            f"export WRF_RA_SW_PHYSICS={params.get('ra_sw_physics', 4)}\n"
            f"export WRF_BL_PBL_PHYSICS={params.get('bl_pbl_physics', 1)}\n"
            f"export WRF_SF_SFCLAY_PHYSICS={params.get('sf_sfclay_physics', 1)}\n"
            f"export WRF_SF_SURFACE_PHYSICS={params.get('sf_surface_physics', 2)}\n"
            f"export WRF_SF_URBAN_PHYSICS={params.get('sf_urban_physics', 0)}\n"
            f"export WRF_NUM_SOIL_LAYERS={params.get('num_soil_layers', 4)}\n"
            f"export WRF_NUM_LAND_CAT={params.get('num_land_cat', 21)}\n"
            f"export WRF_RADT={params.get('radt', 5)}\n"
            f"export WRF_MAX_DOM={params.get('max_dom', 2)}\n"
            f"export WRF_DX={params.get('dx_d01', 27000)}\n"
            # 逐层域名参数 (outside-in, D01 为最外层)
            f"export WRF_DX_D01={params.get('dx_d01', 27000)}\n"
            f"export WRF_DY_D01={params.get('dy_d01', 27000)}\n"
            f"export WRF_E_WE_D01={params.get('e_we_d01', 100)}\n"
            f"export WRF_E_SN_D01={params.get('e_sn_d01', 80)}\n"
            f"export WRF_DX_D02={params.get('dx_d02', 9000)}\n"
            f"export WRF_DY_D02={params.get('dy_d02', 9000)}\n"
            f"export WRF_E_WE_D02={params.get('e_we_d02', 67)}\n"
            f"export WRF_E_SN_D02={params.get('e_sn_d02', 49)}\n"
            f"export WRF_DX_D03={params.get('dx_d03', 0)}\n"
            f"export WRF_DY_D03={params.get('dy_d03', 0)}\n"
            f"export WRF_E_WE_D03={params.get('e_we_d03', 0)}\n"
            f"export WRF_E_SN_D03={params.get('e_sn_d03', 0)}\n"
            f"export WRF_DX_D04={params.get('dx_d04', 0)}\n"
            f"export WRF_DY_D04={params.get('dy_d04', 0)}\n"
            f"export WRF_E_WE_D04={params.get('e_we_d04', 0)}\n"
            f"export WRF_E_SN_D04={params.get('e_sn_d04', 0)}\n"
            f"export WRF_I_PARENT_START_D02={params.get('i_parent_start_d02', params.get('i_parent_start', 6))}\n"
            f"export WRF_J_PARENT_START_D02={params.get('j_parent_start_d02', params.get('j_parent_start', 6))}\n"
            f"export WRF_I_PARENT_START_D03={params.get('i_parent_start_d03', 6)}\n"
            f"export WRF_J_PARENT_START_D03={params.get('j_parent_start_d03', 6)}\n"
            f"export WRF_I_PARENT_START_D04={params.get('i_parent_start_d04', 6)}\n"
            f"export WRF_J_PARENT_START_D04={params.get('j_parent_start_d04', 6)}\n"
            f"bash {hpc_runner.name} </dev/null 2>&1 | tee wrf_run_{tag}.log\n"
        )

        script_path = f"{HPC_REMOTE_DIR}/wrf_start_{tag}.sh"
        log_path = f"{HPC_REMOTE_DIR}/wrf_nohup_{tag}.log"

        _append_log(task, f"[系统] 在超算上创建启动脚本并提交 WRF...")
        _append_log(task, f"[命令] bash {hpc_runner.name} (数据源 {source_label}，开始 {params['start_year']}-{params['start_month']:02d}-{params['start_day']:02d} ~ {params['end_year']}-{params['end_month']:02d}-{params['end_day']:02d})")

        start_result = hpc.put_text_as_file(start_script, script_path)
        if start_result["returncode"] != 0:
            _append_log(task, "[错误] 传输启动脚本失败")
            raise RuntimeError(f"传输启动脚本失败: {start_result['stderr'][-300:]}")
        if start_result.get("remote_sha256"):
            _append_log(task, f"[系统] 启动脚本远端 SHA256: {start_result['remote_sha256']}")
        _verify_remote_shell_script(hpc, task, script_path, Path(script_path).name)

        start_cmd = f"chmod +x {script_path} && nohup {script_path} > {log_path} 2>&1 & echo PID:$!"
        result = hpc.execute(start_cmd, timeout=60, check_exit_code=True)
        pid_match = re.search(r"PID:(\d+)", result["stdout"])
        pid = pid_match.group(1) if pid_match else ""
        if not pid or not pid.isdigit():
            _append_log(task, f"[错误] 未能获取有效 PID，stdout: {result['stdout'][:200]}")
            raise RuntimeError("WRF 启动失败：未能获取有效进程 PID")
        task["hpc_pid"] = pid
        with tasks_lock:
            task.setdefault("runtime_details", {})["pid"] = pid
        _append_log(task, f"[成功] WRF 模拟已启动 (PID: {pid})")
        _update_task_stage(task, "wrf", log=f"WRF 模拟已启动 (PID: {pid})，等待运行完成...")

        # 轮询等待完成（复用同一 SSH 会话）
        wrf_work_dir = f"{HPC_REMOTE_DIR}/WRF_{tag}/run"
        wps_work_dir = f"{HPC_REMOTE_DIR}/WPS_{tag}"
        domain_ids = [f"d0{i}" for i in range(1, int(params.get("max_dom", 1) or 1) + 1)]
        remote_log_paths = [
            ("阶段", f"{HPC_REMOTE_DIR}/stage_status_{tag}.jsonl"),
            ("主流程", f"{HPC_REMOTE_DIR}/wrf_run_{tag}.log"),
            ("启动脚本", script_path),
            ("geogrid", f"{wps_work_dir}/geogrid.log"),
            ("ungrib", f"{wps_work_dir}/ungrib.log"),
            ("metgrid", f"{wps_work_dir}/metgrid.log"),
            ("real", f"{wrf_work_dir}/real.log"),
            ("wrf", f"{wrf_work_dir}/wrf.log"),
            ("wrf-rsl", f"{wrf_work_dir}/rsl.error.0000"),
        ]
        remote_seen = {}
        max_wait = 7200
        waited = 0
        data_stage_no_progress_logged = False
        _append_log(task, f"[系统] 每 {HPC_LOG_POLL_SECONDS} 秒同步超算阶段和 WPS/WRF 日志（最长 {max_wait//3600} 小时）...")
        start_dt, end_dt = params_to_dt_range(params)
        expected_count = int((end_dt - start_dt).total_seconds() / 3600) + 1
        while waited < max_wait:
            time.sleep(HPC_LOG_POLL_SECONDS)
            waited += HPC_LOG_POLL_SECONDS
            stage_result = _sync_remote_logs(hpc, task, remote_log_paths, remote_seen)
            if stage_result.get("failed"):
                raise RuntimeError(stage_result.get("error") or "远端任务失败")
            stage_data = task.get("stage_status", {}) or {}
            if stage_data.get("stage") == "data" and stage_data.get("status") == "running":
                msg = stage_data.get("message") or "ERA5 数据准备中"
                _update_task_stage(task, "data", log=msg)
                if waited >= 180 and not data_stage_no_progress_logged:
                    _append_log(task, "[诊断] ERA5 数据准备超过 3 分钟无进展，请检查远端数据路径和运行日志")
                    data_stage_no_progress_logged = True
                continue
            check_cmd = "; ".join(
                f"printf '{dom}:'; ls {wrf_work_dir}/wrfout_{dom}_* 2>/dev/null | wc -l"
                for dom in domain_ids
            )
            result = hpc.execute(check_cmd, timeout=30)
            counts = {}
            for line in result["stdout"].splitlines():
                m = re.search(r"(d0[1-4]):\s*(\d+)", line.strip())
                if m:
                    counts[m.group(1)] = int(m.group(2))
            count_text = ", ".join(f"{dom}:{counts.get(dom, 0)}/{expected_count}" for dom in domain_ids)
            with tasks_lock:
                task["wrfout_counts"] = {dom: f"{counts.get(dom, 0)}/{expected_count}" for dom in domain_ids}
                task["progress_message"] = f"已等待 {waited//60} 分钟，WRF 输出文件: {count_text}"
            if waited == HPC_LOG_POLL_SECONDS or waited % 300 < HPC_LOG_POLL_SECONDS:
                _append_log(task, f"[进度] 已等待 {waited//60} 分钟, wrfout 文件数: {count_text}", source="summary")
            _update_task_stage(task, "wrf", log=f"已等待 {waited//60} 分钟, wrfout 文件数: {count_text}")
            success_check = hpc.execute(f"grep -q 'SUCCESS COMPLETE WRF' {wrf_work_dir}/rsl.error.0000 2>/dev/null", timeout=30)
            if success_check.get("returncode") == 0:
                _append_log(task, "[成功] rsl.error.0000 显示 WRF 已成功完成")
                _sync_remote_logs(hpc, task, remote_log_paths, remote_seen)
                time.sleep(10)
                break
            if counts and all(counts.get(dom, 0) >= expected_count for dom in domain_ids):
                _append_log(task, f"[成功] WRF 运行完成")
                _sync_remote_logs(hpc, task, remote_log_paths, remote_seen)
                time.sleep(10)
                break

        if waited >= max_wait:
            raise RuntimeError("WRF 运行超时（2小时）")

        # 下载 wrfout 文件（复用同一 SSH 会话），按日期+经纬度保存子目录
        _update_task_stage(task, "download", log="正在获取文件列表...")
        _append_log(task, f"[系统] 获取 wrfout 文件列表...")
        local_out_dir = task_result_dir(task, params)
        os.makedirs(local_out_dir, exist_ok=True)
        _append_log(task, f"[系统] 保存到: {local_out_dir}")

        download_cmd = f"ls {wrf_work_dir}/wrfout_d0*_*"
        result = hpc.execute(download_cmd, timeout=30)
        remote_files = [f.strip() for f in result["stdout"].strip().split("\n") if f.strip()]
        total = len(remote_files)
        _append_log(task, f"[系统] 共 {total} 个 wrfout 文件，开始下载到本地...")
        _update_task_stage(task, "download", log=f"共 {total} 个文件，开始下载...")
        for i, rf in enumerate(remote_files):
            fname = Path(rf).name
            m = re.match(r"wrfout_(d0[1-4])_", fname)
            domain_dir = local_out_dir / m.group(1) if m else local_out_dir
            os.makedirs(domain_dir, exist_ok=True)
            local_path = domain_dir / fname
            _append_log(task, f"[下载] ({i+1}/{total}) {fname}")
            _update_task_stage(task, "download", log=f"下载: {fname} ({i+1}/{total})")
            res = hpc.get_file(rf, str(local_path))
            if res["returncode"] != 0:
                _append_log(task, f"[错误] 下载失败: {fname}")
                _update_task_stage(task, "download", log=f"下载失败: {fname} - {res['stderr'][-100:]}")
        _append_log(task, "[成功] 所有文件下载完成")

    finally:
        hpc.close()

    _finalize_task_outputs(task, params, task_result_dir(task, params), "hpc")


def make_log_callback(task):
    """为任务创建日志回调函数，SSH/scp 输出通过它推送到 SSE"""
    def callback(line):
        _append_log(task, line)
    return callback


def _remote_shell_path(path):
    """远端命令中的路径转义；保留开头 ~ 让 shell 能展开家目录。"""
    path = str(path)
    if path.startswith("~/"):
        return "~/" + shlex.quote(path[2:])
    return shlex.quote(path)


def _verify_remote_shell_script(hpc, task, remote_path, label):
    """校验远端 shell 脚本语法；失败时把上下文写入任务日志并阻止启动。"""
    quoted = _remote_shell_path(remote_path)
    result = hpc.execute(f"bash -n {quoted} 2>&1", timeout=30)
    if result.get("returncode") == 0:
        _append_log(task, f"[成功] {label} 语法校验通过")
        return

    output = (result.get("stdout") or "").strip()
    _append_log(task, f"[错误] {label} 语法校验失败")
    if output:
        for line in output.splitlines()[-8:]:
            _append_log(task, f"[{label}] {line}")
    context = hpc.execute(f"nl -ba {quoted} | tail -80", timeout=30)
    context_text = (context.get("stdout") or "").strip()
    if context_text:
        _append_log(task, f"[{label}] 末尾上下文:")
        for line in context_text.splitlines()[-20:]:
            _append_log(task, f"[{label}] {line}")
    raise RuntimeError(f"{label} 语法校验失败: {(output.splitlines() or ['未知错误'])[-1]}")


def _verify_remote_text_contains(hpc, task, remote_path, label, required_strings):
    """校验远端文本包含关键字段，防止旧脚本或启动脚本被执行。"""
    quoted = _remote_shell_path(remote_path)
    missing = []
    for text in required_strings:
        pattern = shlex.quote(text)
        result = hpc.execute(f"grep -F -- {pattern} {quoted} >/dev/null 2>&1", timeout=30)
        if result.get("returncode") != 0:
            missing.append(text)
    if not missing:
        _append_log(task, f"[成功] {label} 关键字段校验通过")
        return
    _append_log(task, f"[错误] {label} 关键字段缺失: {', '.join(missing)}")
    context = hpc.execute(f"tail -80 {quoted}", timeout=30)
    context_text = (context.get("stdout") or "").strip()
    if context_text:
        _append_log(task, f"[{label}] 末尾上下文:")
        for line in context_text.splitlines()[-20:]:
            _append_log(task, f"[{label}] {line}")
    raise RuntimeError(f"{label} 版本不一致，缺少: {', '.join(missing)}")


def _strip_ansi(text):
    return re.sub(r"\x1b\[[0-9;]*m", "", text or "")


def _log_source_for_label(label):
    if label in {"geogrid", "ungrib", "metgrid"}:
        return "wps"
    if label in {"real", "wrf", "wrf-rsl"}:
        return "wrf"
    if label == "启动脚本":
        return "diagnostic"
    if label == "阶段":
        return "summary"
    if label == "主流程":
        return "summary"
    return "diagnostic"


def _should_promote_remote_line(label, line):
    if label == "阶段":
        return False
    if label == "主流程":
        keywords = (
            "[✓ INFO]", "[✗ ERROR]", "[ERROR]", "ERROR:", "错误", "失败", "完成",
            "运行geogrid", "运行ungrib", "运行metgrid", "运行real", "运行WRF",
            "SUCCESS COMPLETE WRF",
        )
        return any(key in line for key in keywords)
    if label == "wrf-rsl":
        return "SUCCESS COMPLETE WRF" in line or "FATAL" in line or "ERROR" in line
    return "ERROR" in line or "FATAL" in line or "错误" in line or "失败" in line


def _remote_new_lines(hpc, path, state):
    quoted = _remote_shell_path(path)
    count_result = hpc.execute(f"test -f {quoted} && wc -l < {quoted} || true", timeout=20)
    count_text = (count_result.get("stdout") or "").strip()
    match = re.search(r"(\d+)", count_text)
    if not match:
        return count_result.get("stdout", "").splitlines(), len(count_result.get("stdout", "").splitlines())

    total_lines = int(match.group(1))
    last_line = int(state.get("line", 0) or 0)
    if total_lines < last_line:
        last_line = 0
    if total_lines == last_line:
        return [], total_lines
    if last_line == 0 and total_lines > 120:
        start_line = total_lines - 119
    else:
        start_line = last_line + 1
    tail_result = hpc.execute(f"tail -n +{start_line} {quoted}", timeout=20)
    return tail_result.get("stdout", "").splitlines(), total_lines


def _sync_remote_logs(hpc, task, remote_paths, seen_counts):
    """读取远端关键日志的新增行，让任务页能看到 WPS/WRF 内部进度。"""
    result_state = {"failed": False, "error": ""}
    for label, path in remote_paths:
        try:
            state = seen_counts.get(path)
            if not isinstance(state, dict):
                state = {"line": int(state or 0)}
            raw_lines, total_lines = _remote_new_lines(hpc, path, state)
        except Exception as e:
            _append_log(task, f"[远端日志] {label} 读取失败: {e}", source="diagnostic", summary=False)
            continue
        lines = [_strip_ansi(line).strip() for line in raw_lines]
        lines = [line for line in lines if line and not line.startswith("$ ") and not line.startswith("EC:")]
        source = _log_source_for_label(label)
        for line in lines:
            display_line = f"[{label}] {line}"
            _append_log(task, display_line, source=source, summary=_should_promote_remote_line(label, line))
            if label == "阶段":
                try:
                    data = json.loads(line)
                    with tasks_lock:
                        task["remote_stage"] = data.get("stage", "")
                        task["stage_status"] = data
                        if data.get("status") in ("error", "failed") or data.get("stage") == "failed":
                            task["remote_error_summary"] = data.get("message", "")
                            result_state["failed"] = True
                            result_state["error"] = data.get("message", "") or "远端任务失败"
                    _apply_runtime_stage(task, data)
                    message = data.get("message") or f"{data.get('stage', '')}/{data.get('status', '')}"
                    if message:
                        _append_log(task, f"[阶段] {message}", source="summary")
                        with tasks_lock:
                            task["log"] = message
                            task["progress_message"] = message
                except Exception:
                    pass
        seen_counts[path] = {"line": total_lines}
    return result_state


def _apply_runtime_stage(task, stage_data):
    """将本机/远端 wrf.sh 的内部阶段映射到统一页面流程。

    远端脚本的 done 只代表模型阶段结束；结果下载和可视化仍需由 Web
    服务完成，因此不能在此提前把页面标记为完成。
    """
    stage = str(stage_data.get("stage", "") or "")
    status = str(stage_data.get("status", "") or "")
    message = stage_data.get("message") or ""
    if status in {"error", "failed"} or stage == "failed":
        return
    if stage == "done":
        _update_task_stage(task, "wrf", log=message or "WRF 模型计算完成，准备归档结果")
        return
    if stage in TASK_STAGE_STEPS:
        _update_task_stage(task, stage, log=message)


def find_color_schemes():
    """获取颜色方案配置（供模板使用）"""
    from wrfautosystemmap import WRFVisualizer
    v = WRFVisualizer()
    return v.color_schemes


def _update_step(task, step, step_name, log=""):
    """更新任务步骤状态"""
    with tasks_lock:
        if task.get("status") == "cancelled":
            return
        task["current_step"] = step
        task["stage"] = step_name
        task["status"] = "running"
        if log:
            task["log"] = log


def _infer_log_source(line):
    text = str(line or "")
    lower_text = text.lower()
    if text.startswith("[GFS]") or text.startswith("[ERA5]") or "gfs缓存" in text or "gfs cycle" in lower_text:
        return "data"
    if text.startswith("[下载]"):
        return "data"
    if text.startswith("[诊断]") or text.startswith("[远端日志]") or text.startswith("[启动脚本]") or "语法校验" in text or "关键字段" in text:
        return "diagnostic"
    if (text.startswith("[geogrid]") or text.startswith("[ungrib]") or text.startswith("[metgrid]")
            or any(marker in lower_text for marker in ("geogrid", "ungrib", "metgrid", "link_grib", "namelist.wps"))):
        return "wps"
    if (text.startswith("[real]") or text.startswith("[wrf]") or text.startswith("[wrf-rsl]")
            or any(marker in lower_text for marker in ("real.exe", "wrf.exe", "rsl.error", "namelist.input", "timing for"))):
        return "wrf"
    return "summary"


def _append_log(task, line, source=None, summary=True):
    """追加日志行到任务状态，带时间戳"""
    from datetime import datetime
    ts = datetime.now().strftime("%H:%M:%S")
    source = source or _infer_log_source(line)
    item = {"time": ts, "text": line, "source": source}
    with tasks_lock:
        dedupe = task.setdefault("_log_dedupe", set())
        dedupe_key = (source, line)
        if dedupe_key in dedupe:
            return
        dedupe.add(dedupe_key)
        if len(dedupe) > 1200:
            task["_log_dedupe"] = set(list(dedupe)[-800:])

        log_sources = task.get("log_sources", {})
        source_logs = log_sources.get(source, [])
        source_logs.append(item)
        if len(source_logs) > 500:
            source_logs[:] = source_logs[-500:]
        log_sources[source] = source_logs
        task["log_sources"] = log_sources

        if summary:
            logs = task.get("logs", [])
            logs.append(item)
            if len(logs) > 300:
                logs[:] = logs[-300:]
            task["logs"] = logs
            task["log"] = line
            task["progress_message"] = line


def _finish_task(task):
    """标记任务完成"""
    with tasks_lock:
        if task.get("status") == "cancelled":
            return
        task["status"] = "done"
        task["stage"] = "done"
        task["current_step"] = 5


# === Flask 路由 ===

@app.route("/")
def index():
    return render_template_string(INDEX_HTML)


@app.route("/config")
def config_page():
    return render_template_string(CONFIG_HTML)


@app.route("/task/<task_id>")
def task_page(task_id):
    with tasks_lock:
        exists = task_id in tasks
    if not exists:
        return render_template_string(
            TASK_HTML.replace("__TASK_ID__", task_id),
        ), 404
    return render_template_string(TASK_HTML.replace("__TASK_ID__", task_id))


@app.route("/api/physics-options")
def physics_options():
    """返回物理参数可选值和预设方案"""
    return jsonify({
        "options": PHYSICS_OPTIONS,
        "presets": PHYSICS_PRESETS,
        "compat_rules": [list(r) for r in PHYSICS_COMPAT_RULES],
    })


@app.route("/submit", methods=["POST"])
def submit():
    data = request.json
    required = ["start_year", "start_month", "start_day", "start_hour",
                "end_year", "end_month", "end_day", "end_hour",
                "ref_lat", "ref_lon"]
    for key in required:
        if key not in data:
            return jsonify({"error": f"缺少参数: {key}"}), 400

    # 校验日期合法性（结束必须晚于开始）
    lat, lon = float(data.get("ref_lat", 0)), float(data.get("ref_lon", 0))
    if lat < -90 or lat > 90:
        return jsonify({"error": "纬度超出范围 (-90 ~ 90)"}), 400
    if lon < -180 or lon > 180:
        return jsonify({"error": "经度超出范围 (-180 ~ 180)"}), 400

    try:
        st = datetime(data["start_year"], data["start_month"], data["start_day"], data["start_hour"])
        et = datetime(data["end_year"], data["end_month"], data["end_day"], data["end_hour"])
    except (ValueError, TypeError):
        return jsonify({"error": "日期参数无效，请检查年月日时"}), 400
    if et <= st:
        return jsonify({"error": f"结束时间 ({data['end_year']}-{data['end_month']:02d}-{data['end_day']:02d}) 必须晚于开始时间 ({data['start_year']}-{data['start_month']:02d}-{data['start_day']:02d})"}), 400

    # 限制时间跨度不超过 30 天
    if (et - st).days > 30:
        return jsonify({"error": "模拟时间跨度不能超过 30 天"}), 400

    # 物理参数处理：预设优先，自定义覆盖
    physics_preset = data.get("physics_preset", "")
    if physics_preset and physics_preset in PHYSICS_PRESETS:
        preset_params = PHYSICS_PRESETS[physics_preset]
        for k, v in preset_params.items():
            if k not in data:  # 预设值不覆盖用户明确指定的值
                data[k] = v
    # 如果没有任何物理参数传入，使用默认预设
    if not any(k in data for k in ["mp_physics", "cu_physics", "ra_lw_physics"]):
        default_preset = PHYSICS_PRESETS.get("默认通用", {})
        for k, v in default_preset.items():
            data.setdefault(k, v)

    # 确保所有物理参数都是整数类型
    for k in PHYSICS_PRESETS.get("默认通用", {}).keys():
        if k in data:
            try:
                data[k] = int(data[k])
            except (TypeError, ValueError):
                return jsonify({"error": f"{k} 必须是整数"}), 400

    # 校验物理参数兼容性
    is_valid, warnings = validate_physics(data)
    if warnings:
        # 记录警告但不阻止提交（前端已校验）
        import logging
        logging.warning(f"物理参数兼容性警告: {'; '.join(warnings)}")

    # 数据源参数
    execution_mode = str(data.get("execution_mode", WRF_EXECUTION_MODE) or WRF_EXECUTION_MODE).lower()
    if execution_mode not in ("local", "hpc"):
        return jsonify({"error": "execution_mode 必须是 local 或 hpc"}), 400
    data["execution_mode"] = execution_mode
    data_source = data.get("data_source", "era5")
    if data_source not in ("era5", "gfs"):
        data_source = "era5"
    data["data_source"] = data_source
    if execution_mode == "local" and data_source != "gfs":
        return jsonify({"error": "本地 Mac 任务仅支持 GFS 数据源"}), 400
    try:
        data["gfs_file_interval_hours"] = int(data.get("gfs_file_interval_hours", GFS_DEFAULT_FILE_INTERVAL_HOURS))
    except (TypeError, ValueError):
        return jsonify({"error": "gfs_file_interval_hours 必须是 1/3/6/12/24"}), 400
    if data["gfs_file_interval_hours"] not in (1, 3, 6, 12, 24):
        return jsonify({"error": "gfs_file_interval_hours 必须是 1/3/6/12/24"}), 400
    data["assimilation_scheme"] = str(data.get("assimilation_scheme", "off") or "off")
    if data["assimilation_scheme"] not in ASSIMILATION_SCHEMES:
        return jsonify({"error": "assimilation_scheme 无效"}), 400
    if data_source == "gfs":
        try:
            apply_gfs_auto_72h(data)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
    # 自动设置 num_metgrid_levels
    if "num_metgrid_levels" not in data:
        data["num_metgrid_levels"] = 34 if data_source == "gfs" else 38
    else:
        try:
            data["num_metgrid_levels"] = int(data["num_metgrid_levels"])
        except (TypeError, ValueError):
            return jsonify({"error": "num_metgrid_levels 必须是整数"}), 400
    # 当前 GFS 处理链使用 WPS 标准 GFS Vtable，其 met_em 文件固定为 34 层。
    # 强制统一该值，避免前端旧页面、API 调用或预设遗留的 ERA5=38 导致
    # real.exe 在初始化阶段报 SIZE MISMATCH。
    if data_source == "gfs":
        data["num_metgrid_levels"] = 34

    # 域名参数校验 (支持 D01-D04)
    try:
        data["max_dom"] = int(data.get("max_dom", 1))
    except (TypeError, ValueError):
        return jsonify({"error": "max_dom 必须是整数"}), 400
    if data["max_dom"] < 1 or data["max_dom"] > 4:
        return jsonify({"error": "嵌套层数必须在 1-4 之间"}), 400

    # 校验并填充每层域名参数
    for lvl in range(1, data["max_dom"] + 1):
        for field in ["dx", "dy", "e_we", "e_sn"]:
            key = f"{field}_d0{lvl}"
            default = {1: {"dx": 27000, "dy": 27000, "e_we": 100, "e_sn": 80},
                       2: {"dx": 9000, "dy": 9000, "e_we": 79, "e_sn": 61},
                       3: {"dx": 3000, "dy": 3000, "e_we": 64, "e_sn": 46},
                       4: {"dx": 1000, "dy": 1000, "e_we": 55, "e_sn": 40}}.get(lvl, {}).get(field, 0)
            try:
                data[key] = int(data.get(key, default))
            except (TypeError, ValueError):
                return jsonify({"error": f"{key} 必须是整数"}), 400
            if data[key] <= 0:
                return jsonify({"error": f"{key} 必须大于 0"}), 400

    # 嵌套比校验 (dx 和 dy)
    for lvl in range(2, data["max_dom"] + 1):
        parent_dx = data[f"dx_d0{lvl-1}"]
        child_dx = data[f"dx_d0{lvl}"]
        parent_dy = data[f"dy_d0{lvl-1}"]
        child_dy = data[f"dy_d0{lvl}"]
        if child_dx >= parent_dx or child_dy >= parent_dy:
            return jsonify({"error": f"D0{lvl} 分辨率不能大于等于 D0{lvl-1}"}), 400
        ratio_x = round(parent_dx / child_dx)
        ratio_y = round(parent_dy / child_dy)
        if ratio_x != ratio_y:
            return jsonify({"error": f"dx/dy 嵌套比必须一致 (dx:{ratio_x}, dy:{ratio_y})"}), 400
        if ratio_x not in (3, 5):
            return jsonify({"error": f"dx/dy 嵌套比 ({ratio_x}) 仅支持 3 或 5"}), 400
        data[f"grid_ratio_d0{lvl}"] = ratio_x
        data[f"e_we_d0{lvl}"] = normalize_nested_grid_count(data[f"e_we_d0{lvl}"], ratio_x)
        data[f"e_sn_d0{lvl}"] = normalize_nested_grid_count(data[f"e_sn_d0{lvl}"], ratio_x)

    data["i_parent_start_d01"] = 1
    data["j_parent_start_d01"] = 1
    for lvl in range(2, data["max_dom"] + 1):
        for axis, legacy_key in (("i", "i_parent_start"), ("j", "j_parent_start")):
            key = f"{axis}_parent_start_d0{lvl}"
            default = data.get(legacy_key, 11) if lvl == 2 else 6
            try:
                data[key] = int(data.get(key, default))
            except (TypeError, ValueError):
                return jsonify({"error": f"{key} 必须是整数"}), 400
            if data[key] < 1:
                return jsonify({"error": f"{key} 必须大于等于 1"}), 400

    # 子域边界检查
    for lvl in range(2, data["max_dom"] + 1):
        ip = data[f"i_parent_start_d0{lvl}"]
        jp = data[f"j_parent_start_d0{lvl}"]
        ratio = data[f"grid_ratio_d0{lvl}"]
        child_width_on_parent = (data[f"e_we_d0{lvl}"] - 1) / ratio
        child_height_on_parent = (data[f"e_sn_d0{lvl}"] - 1) / ratio
        child_end_i = ip + child_width_on_parent
        child_end_j = jp + child_height_on_parent
        if child_end_i > data[f"e_we_d0{lvl-1}"]:
            return jsonify({"error": f"D0{lvl} 不能超出 D0{lvl-1} 的 EW 边界"}), 400
        if child_end_j > data[f"e_sn_d0{lvl-1}"]:
            return jsonify({"error": f"D0{lvl} 不能超出 D0{lvl-1} 的 NS 边界"}), 400
    # 最小网格数检查
    for lvl in range(1, data["max_dom"] + 1):
        if data[f"e_we_d0{lvl}"] < 10 or data[f"e_sn_d0{lvl}"] < 10:
            return jsonify({"error": f"D0{lvl} 网格数不能小于 10"}), 400

    display_id = task_display_id(data)
    task_id = display_id

    # 判断是否需要超算
    # 优先级：默认快速路径 > 精确匹配本地 viz > 精确匹配本地 wrfout > 时间包含匹配 viz/wrfout > 超算
    is_default = params_equal(data, DEFAULT_PARAMS)
    covered, _ = local_wrfout_covers(data)
    viz_exists = find_viz_for_params(data)
    cov_source, cov_name = find_local_coverage(data)
    needs_hpc = not (is_default and find_existing_viz()) and not covered and not viz_exists and not cov_source
    needs_password = needs_hpc and data["execution_mode"] == "hpc"

    with tasks_lock:
        tasks[task_id] = {
            "status": "pending",
            "params": data,
            "display_id": display_id,
            "params_summary": task_params_summary(data),
            "current_step": 0,
            "needs_password": needs_password,
            "log": "",
            "viz_url": "",
            "error": None,
        }

    run_task(task_id, data)
    return jsonify({"task_id": task_id, "needs_password": needs_password})


@app.route("/api/tasks")
def api_tasks():
    """返回当前进程内未结束任务摘要，不包含密码。"""
    unfinished = []
    with tasks_lock:
        for task_id, task in tasks.items():
            if task.get("status") in {"done", "error", "cancelled"}:
                continue
            unfinished.append(task_public_snapshot(task_id, task))
    unfinished.sort(key=lambda item: item["id"], reverse=True)
    return jsonify(unfinished)


@app.route("/api/tasks/<task_id>")
def api_task(task_id):
    """返回单个任务当前状态，不包含密码。"""
    with tasks_lock:
        task = tasks.get(task_id)
        if not task:
            return jsonify({"error": "任务不存在"}), 404
        snapshot = task_public_snapshot(task_id, task)
    return jsonify(snapshot)


@app.route("/password", methods=["POST"])
def set_password():
    data = request.json
    task_id = data.get("task_id")
    password = data.get("password")
    if task_id not in tasks:
        return jsonify({"error": "任务不存在"}), 404
    with tasks_lock:
        tasks[task_id]["password"] = password
        tasks[task_id]["needs_password"] = False
    return jsonify({"status": "ok"})


@app.route("/cancel/<task_id>", methods=["POST"])
def cancel(task_id):
    if task_id in tasks:
        with tasks_lock:
            tasks[task_id]["status"] = "cancelled"
    return jsonify({"status": "ok"})


@app.route("/stream/<task_id>")
def stream(task_id):
    """SSE 事件流"""
    def generate():
        last_step = -1
        last_log = ""
        while True:
            with tasks_lock:
                task = tasks.get(task_id, {})
            if not task:
                yield f"data: {json.dumps({'status': 'error', 'error': '任务不存在'})}\n\n"
                break

            status = task.get("status", "pending")
            step = task.get("current_step", 0)
            log = task.get("log", "")
            logs = task.get("logs", [])

            data = {
                "status": status,
                "display_id": task.get("display_id", task_id),
                "stage": task.get("stage", ""),
                "remote_stage": task.get("remote_stage", ""),
                "stage_status": task.get("stage_status", {}),
                "remote_error_summary": task.get("remote_error_summary", ""),
                "upload_method": task.get("upload_method", ""),
                "runtime_details": task.get("runtime_details", {}),
                "current_step": step,
                "log": log,
                "logs": logs,
                "log_sources": task.get("log_sources", {}),
                "progress_message": task.get("progress_message", log),
                "wrfout_counts": task.get("wrfout_counts", {}),
                "gfs_total_count": task.get("gfs_total_count", 0),
                "gfs_downloaded_count": task.get("gfs_downloaded_count", 0),
                "gfs_uploaded_count": task.get("gfs_uploaded_count", 0),
                "gfs_verified_count": task.get("gfs_verified_count", 0),
                "params_summary": task.get("params_summary") or task_params_summary(task.get("params", {})),
            }

            if status == "done":
                data["viz_url"] = task.get("viz_url", "")
                yield f"data: {json.dumps(data)}\n\n"
                break
            elif status == "error":
                data["error"] = task.get("error", "未知错误")
                yield f"data: {json.dumps(data)}\n\n"
                break
            elif status == "cancelled":
                data["error"] = "任务已被用户取消"
                yield f"data: {json.dumps(data)}\n\n"
                break

            if step != last_step or log != last_log:
                yield f"data: {json.dumps(data)}\n\n"
                last_step = step
                last_log = log

            time.sleep(1)
    return Response(generate(), mimetype="text/event-stream")


@app.route("/visualize/<viz_id>")
def visualize(viz_id):
    """可视化页面（Flask 渲染，非静态 HTML）"""
    color_schemes = find_color_schemes()
    return render_template(
        "visualization.html",
        viz_id=viz_id,
        color_schemes=color_schemes
    )


@app.route("/api/viz-data/<viz_id>/<data_type>")
def viz_data(viz_id, data_type):
    """提供可视化数据 JSON 文件"""
    allowed = {"polygons", "variables", "meta"}
    if data_type not in allowed:
        return jsonify({"error": "不支持的数据类型"}), 400
    viz_dir = resolve_viz_dir(viz_id)
    if not viz_dir:
        return jsonify({"error": "非法 viz_id"}), 400
    domain = request.args.get("domain", "").lower()
    if domain:
        if not DOMAIN_RE.fullmatch(domain):
            return jsonify({"error": "非法 domain"}), 400
        domain_file = viz_dir / domain / f"{data_type}.json"
        file_path = domain_file if domain_file.exists() else viz_dir / f"{data_type}.json"
    else:
        file_path = viz_dir / f"{data_type}.json"
    if not file_path.exists():
        return jsonify({"error": "数据不存在"}), 404
    return send_file(str(file_path), mimetype="application/json")


@app.route("/api/history")
def history():
    """扫描 outdata/viz/ 目录，返回去重后的可视化任务列表"""
    items = []

    known_sigs = set()

    # 处理 default 可视化（符号链接）
    default_viz = OUTPUT_DIR / "viz" / "default"
    if default_viz.is_symlink() and default_viz.exists():
        meta_path = default_viz / "meta.json"
        if meta_path.exists():
            try:
                with open(meta_path) as fh:
                    meta = json.load(fh)
                center = meta.get("center", [0, 0])
                tlabels = meta.get("time_labels", [])
                if tlabels:
                    items.append({
                        "start": tlabels[0][:10].replace("-", ""),
                        "end": tlabels[-1][:10].replace("-", ""),
                        "lat": round(center[1], 3),
                        "lon": round(center[0], 3),
                        "sig": "default",
                        "display_id": meta.get("file_name", "default"),
                        "data_source": meta.get("data_source", ""),
                        "max_dom": len(meta.get("available_domains", [])) or 1,
                        "has_viz": True,
                        "wrfout_count": 0,
                        "view_url": "/visualize/default",
                    })
                    known_sigs.add("default")
            except Exception:
                pass

    # 扫描所有 viz 子目录，按 meta.json 读取信息
    for vd in sorted(OUTPUT_DIR.glob("viz/*"), reverse=True):
        if not vd.is_dir() or vd.is_symlink():
            continue
        vname = vd.name
        if vname in known_sigs:
            continue
        meta_path = vd / "meta.json"
        if not meta_path.exists():
            continue
        try:
            with open(meta_path) as fh:
                meta = json.load(fh)
            center = meta.get("center", [0, 0])
            tlabels = meta.get("time_labels", [])
            if not tlabels:
                continue
            ts_start = tlabels[0]
            ts_end = tlabels[-1]
            start_fmt = ts_start[:10].replace("-", "")
            end_fmt = ts_end[:10].replace("-", "")
            items.append({
                "start": start_fmt,
                "end": end_fmt,
                "lat": round(center[1], 3),
                "lon": round(center[0], 3),
                "dir_name": "",
                "sig": vname,
                "display_id": meta.get("file_name", vname),
                "data_source": meta.get("data_source", ""),
                "max_dom": len(meta.get("available_domains", [])) or 1,
                "has_viz": True,
                "wrfout_count": 0,
                "view_url": f"/visualize/{vname}",
            })
        except Exception:
            continue

    # 去重：相同时间范围 + 相近中心点（约 0.5 度内）只保留一条
    seen = set()
    deduped = []
    for item in items:
        key = (item["start"], item["end"], round(item["lat"], 1), round(item["lon"], 1))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)

    return jsonify(deduped)


@app.route("/api/history/<path:viz_id>", methods=["DELETE"])
def delete_history(viz_id):
    """删除单个可视化历史目录。"""
    viz_dir = resolve_viz_dir(viz_id)
    if not viz_dir:
        return jsonify({"error": "非法 viz_id"}), 400
    if viz_dir.name == "default" or viz_dir.is_symlink():
        return jsonify({"error": "default 或符号链接结果不能删除"}), 400
    if not viz_dir.exists():
        return jsonify({"error": "历史结果不存在"}), 404
    if not viz_dir.is_dir():
        return jsonify({"error": "历史结果不是目录"}), 400
    try:
        shutil.rmtree(viz_dir)
    except OSError as exc:
        return jsonify({"error": f"删除失败: {exc}"}), 500
    return jsonify({"status": "ok"})


@app.route("/api/generate-viz", methods=["POST"])
def generate_viz():
    """从本地 wrfout 文件生成可视化"""
    data = request.json
    dir_name = data.get("dir_name", "")
    start = data.get("start")
    end = data.get("end")
    lat = data.get("lat")
    lon = data.get("lon")

    if not all([start, end, lat is not None, lon is not None]):
        return jsonify({"error": "缺少参数"}), 400

    if dir_name:
        viz_name = dir_name
    else:
        viz_name = f"{start}_{end}_lat{lat}_lon{lon}"

    wrfout_dir = WRFOUT_DIR / dir_name if dir_name else wrfout_dir_for_params({
        "start_year": int(start[:4]), "start_month": int(start[4:6]), "start_day": int(start[6:8]), "start_hour": 0,
        "end_year": int(end[:4]), "end_month": int(end[4:6]), "end_day": int(end[6:8]), "end_hour": 0,
        "ref_lat": lat, "ref_lon": lon,
    })

    if not wrfout_dir.exists() or not any(wrfout_dir.glob("wrfout_d0*_*")):
        return jsonify({"error": "本地不存在 wrfout 结果文件"}), 404

    try:
        start_dt = datetime(int(start[:4]), int(start[4:6]), int(start[6:8]), 0)
        end_dt = datetime(int(end[:4]), int(end[4:6]), int(end[6:8]), 0)
        run_viz_export(viz_name, start_dt=start_dt, end_dt=end_dt, wrfout_dir=str(wrfout_dir),
                       ref_lat=lat, ref_lon=lon)
        return jsonify({"status": "ok", "view_url": f"/visualize/{viz_name}", "wrfout_dir": str(wrfout_dir)})
    except Exception as e:
        return jsonify({"error": f"可视化生成失败: {e}"}), 500


# === 入口 ===

if __name__ == "__main__":
    import webbrowser

    # 确保路径存在
    os.makedirs(WRFOUT_DIR, exist_ok=True)
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    port = int(os.environ.get("PORT", 8765))
    print(f"\n🌤  WRF 气象数据可视化系统")
    print(f"   {'=' * 40}")
    print(f"   打开浏览器: http://localhost:{port}")
    print(f"   默认参数使用本地数据（无需超算）")
    print(f"   修改参数后将提交到超算 chaosuan")
    print(f"   {'=' * 40}\n")

    webbrowser.open(f"http://localhost:{port}")

    # 启动后自动扫描本地 wrfout 文件并生成可视化；原始输出始终保留。
    def _auto_generate_viz():
        from datetime import timedelta
        try:
            print("  [后台] 扫描本地 wrfout 文件，生成可视化...")
            count = 0

            # 处理根目录默认数据
            root_wrfout = sorted(WRFOUT_DIR.glob("wrfout_d02_*"))
            if root_wrfout:
                dp = DEFAULT_PARAMS
                sd = datetime(dp["start_year"], dp["start_month"], dp["start_day"], dp["start_hour"])
                ed = datetime(dp["end_year"], dp["end_month"], dp["end_day"], dp["end_hour"])
                viz_name = wrfout_tag(dp)
                print(f"  [后台] 处理默认数据 → {viz_name} ...")
                try:
                    if not find_existing_viz(viz_name):
                        run_viz_export(viz_name, start_dt=sd, end_dt=ed,
                                       ref_lat=dp["ref_lat"], ref_lon=dp["ref_lon"])
                    # 更新 default 符号链接
                    default_link = OUTPUT_DIR / "viz" / "default"
                    if default_link.is_symlink() or default_link.exists():
                        default_link.unlink()
                    os.symlink(viz_name, str(default_link))
                    print(f"  [后台] ✓ 默认数据处理完成，wrfout 已保留: {WRFOUT_DIR}")
                    count += 1
                except Exception as e:
                    print(f"  [后台] ✗ 默认数据处理失败: {e}")

            # 处理子目录中的 wrfout 文件
            for d in sorted(WRFOUT_DIR.iterdir()):
                if not d.is_dir():
                    continue
                m = re.match(r"^(\d{8})_(\d{8})_lat([\d.]+)_lon([\d.-]+)$", d.name)
                if not m:
                    continue
                s, e, lat_str, lon_str = m.groups()
                try:
                    s_dt = datetime.strptime(s, "%Y%m%d")
                    e_dt = datetime.strptime(e, "%Y%m%d")
                    lat, lon = float(lat_str), float(lon_str)
                except ValueError:
                    continue

                wrfout_files = list(d.glob("wrfout_d02_*"))
                if not wrfout_files:
                    continue

                viz_name = d.name

                if find_existing_viz(viz_name):
                    print(f"  [后台] 跳过 {viz_name}（可视化已存在）")
                    continue

                print(f"  [后台] 生成 {viz_name} 的可视化...")
                try:
                    run_viz_export(viz_name, start_dt=s_dt, end_dt=e_dt,
                                   wrfout_dir=str(d), ref_lat=lat, ref_lon=lon)
                    print(f"  [后台] ✓ {viz_name} 可视化已生成，wrfout 已保留: {d}")
                    count += 1
                except Exception as e:
                    print(f"  [后台] ✗ {viz_name} 可视化生成失败: {e}")

            if count > 0:
                print(f"  [后台] 共生成了 {count} 个可视化")
            else:
                print(f"  [后台] 所有 wrfout 已处理完成，无新可视化")
        except Exception as e:
            print(f"  [后台] 扫描异常: {e}")

    if not os.environ.get("WRF_SKIP_AUTO_VIZ"):
        t = threading.Thread(target=_auto_generate_viz, daemon=True)
        t.start()

    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
