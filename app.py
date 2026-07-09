#!/usr/bin/env python3
"""WRF 百度地图可视化系统 - Web 前端"""

import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pexpect
from flask import Flask, jsonify, render_template, render_template_string, request, Response, send_file

# 项目路径
BASE_DIR = Path(__file__).parent
WRFOUT_DIR = BASE_DIR / "wrfoutdata"
OUTPUT_DIR = BASE_DIR / "outdata"
VIZ_SCRIPT = BASE_DIR / "wrfbaidumap.py"
WRF_SH = BASE_DIR / "wrf.sh"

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

# 任务状态管理
tasks = {}
tasks_lock = threading.Lock()

app = Flask(__name__)

# === HTML 模板 ===

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>WRF 气象数据可视化系统</title>
<style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f0f2f5; color: #333; }
.header { background: linear-gradient(135deg, #1a73e8, #0d47a1); color: white; padding: 20px; text-align: center; }
.header h1 { font-size: 24px; margin-bottom: 5px; }
.header p { font-size: 14px; opacity: 0.9; }
.layout { display: flex; gap: 20px; max-width: 1200px; margin: 20px auto; padding: 0 15px; align-items: flex-start; }
.main { flex: 1; min-width: 0; }
.sidebar { width: 300px; flex-shrink: 0; }
.card { background: white; border-radius: 10px; box-shadow: 0 2px 8px rgba(0,0,0,0.1); padding: 24px; margin-bottom: 20px; }
.card h2 { font-size: 18px; margin-bottom: 16px; color: #1a73e8; border-bottom: 2px solid #e8eaf6; padding-bottom: 8px; }
/* 历史任务 */
.hist-item { display: block; padding: 10px 14px; border-radius: 8px; margin-bottom: 8px; background: #f8f9fa; border: 1px solid #eee; cursor: pointer; transition: all .2s; text-decoration: none; color: inherit; }
.hist-item:hover { background: #e3f2fd; border-color: #1a73e8; }
.hist-item .h-date { font-size: 13px; font-weight: 600; color: #333; }
.hist-item .h-coord { font-size: 12px; color: #666; margin-top: 2px; }
.hist-item .h-status { font-size: 11px; margin-top: 4px; display: inline-block; padding: 1px 8px; border-radius: 10px; }
.hist-item .h-status.ok { background: #e8f5e9; color: #2e7d32; }
.hist-item .h-status.wait { background: #fff3e0; color: #e65100; }
.hist-empty { text-align: center; color: #999; font-size: 13px; padding: 20px 0; }
@media (max-width: 1000px) { .layout { flex-direction: column; } .sidebar { width: auto; } }
.form-row { display: flex; gap: 12px; margin-bottom: 12px; }
.form-group { flex: 1; }
.form-group label { display: block; font-size: 13px; font-weight: 600; margin-bottom: 4px; color: #555; }
.form-group input, .form-group select { width: 100%; padding: 8px 10px; border: 1px solid #ddd; border-radius: 6px; font-size: 14px; }
.form-group input:focus { border-color: #1a73e8; outline: none; box-shadow: 0 0 0 2px rgba(26,115,232,0.2); }
.btn { display: inline-flex; align-items: center; gap: 8px; padding: 10px 24px; font-size: 15px; font-weight: 600; border: none; border-radius: 8px; cursor: pointer; transition: all .2s; }
.btn-primary { background: #1a73e8; color: white; }
.btn-primary:hover { background: #1557b0; }
.btn-primary:disabled { background: #93b8f0; cursor: not-allowed; }
.btn-secondary { background: #e8eaf6; color: #333; }
.btn-secondary:hover { background: #c5cae9; }
.actions { display: flex; gap: 12px; align-items: center; margin-top: 16px; }
.actions .hint { font-size: 12px; color: #999; }

/* 状态面板 */
.status-panel { display: none; }
.status-panel.active { display: block; }
.steps { list-style: none; margin: 16px 0; }
.steps li { display: flex; align-items: center; gap: 10px; padding: 10px 14px; border-radius: 8px; margin-bottom: 6px; background: #f5f5f5; color: #999; transition: all .3s; }
.steps li.active { background: #e3f2fd; color: #1565c0; font-weight: 600; }
.steps li.done { background: #e8f5e9; color: #2e7d32; }
.steps li.error { background: #ffebee; color: #c62828; }
.step-icon { width: 24px; text-align: center; font-size: 16px; }
.step-label { flex: 1; }
.step-log { font-size: 12px; color: #666; font-family: monospace; margin-top: 2px; }

/* 实时日志终端 */
.terminal { background: #1e1e1e; color: #d4d4d4; border-radius: 8px; padding: 12px 16px; font-family: "SF Mono", "Fira Code", monospace; font-size: 13px; max-height: 300px; overflow-y: auto; margin-top: 12px; line-height: 1.6; display: none; }
.terminal.active { display: block; }
.terminal .log-line { white-space: pre-wrap; word-break: break-all; }
.terminal .log-time { color: #6a9955; }
.terminal .log-ok { color: #4ec9b0; }
.terminal .log-warn { color: #dcdcaa; }
.terminal .log-err { color: #f44747; }
.terminal .log-cmd { color: #569cd6; }

/* 密码模态框 */
.modal-overlay { display: none; position: fixed; top: 0; left: 0; right: 0; bottom: 0; background: rgba(0,0,0,0.5); z-index: 1000; align-items: center; justify-content: center; }
.modal-overlay.active { display: flex; }
.modal { background: white; border-radius: 12px; padding: 28px; max-width: 440px; width: 90%; box-shadow: 0 20px 60px rgba(0,0,0,0.3); }
.modal h3 { margin-bottom: 12px; font-size: 18px; }
.modal p { font-size: 14px; color: #666; margin-bottom: 16px; }
.modal input { width: 100%; padding: 10px 14px; border: 2px solid #ddd; border-radius: 8px; font-size: 16px; margin-bottom: 12px; }
.modal input:focus { border-color: #1a73e8; outline: none; }
.modal-actions { display: flex; gap: 10px; justify-content: flex-end; }

/* 地图选择器 */
.map-card { padding: 10px; }
#pickMap { width: 100%; height: 360px; border-radius: 8px; border: 1px solid #ddd; cursor: crosshair; }
.coord-hint { font-size: 12px; color: #666; margin-top: 8px; display: flex; gap: 16px; }
.coord-hint span { background: #e3f2fd; padding: 2px 8px; border-radius: 4px; }
/* 专家面板 */
.expert-panel { background: #f8f9fa; border: 1px solid #e0e0e0; border-radius: 8px; padding: 16px; margin-bottom: 12px; }
.expert-panel .section-title { font-size: 14px; font-weight: 600; color: #555; margin-bottom: 10px; border-bottom: 1px solid #e0e0e0; padding-bottom: 6px; }
.param-incompat select, .param-incompat input { border-color: #e53935 !important; box-shadow: 0 0 0 2px rgba(229,57,53,0.2) !important; }
.compat-warning { background: #fff3e0; border-left: 4px solid #ff9800; padding: 8px 12px; border-radius: 4px; margin-top: 8px; font-size: 13px; color: #e65100; display: none; }
.compat-warning.show { display: block; }
.domain-preview { background: #e8f5e9; border: 1px solid #c8e6c9; border-radius: 8px; padding: 12px; margin-top: 12px; font-size: 13px; }
.domain-preview table { width: 100%; border-collapse: collapse; margin-top: 8px; }
.domain-preview th { background: #c8e6c9; padding: 6px 8px; text-align: left; font-size: 12px; }
.domain-preview td { padding: 4px 8px; border-bottom: 1px solid #e0e0e0; font-size: 12px; }
.domain-preview .cfl-ok { color: #2e7d32; }
.domain-preview .cfl-warn { color: #e65100; }
/* 结果区域 */
/* 响应式 */
@media (max-width: 600px) { .form-row { flex-direction: column; } }
</style>
</head>
<body>

<div class="header">
    <h1>🌤 WRF 气象数据可视化系统</h1>
    <p>配置 WRF 模拟参数 &middot; 自动提交到超算 &middot; 生成百度地图可视化</p>
</div>

<div class="layout">
    <div class="main">
        <!-- 配置表单 -->
        <div class="card">
            <h2>模拟参数配置</h2>
            <form id="configForm">
                <div class="form-row">
                    <div class="form-group">
                        <label>模拟开始日期</label>
                        <input type="date" id="startDate" value="2025-04-01">
                    </div>
                    <div class="form-group">
                        <label>开始时间 (UTC)</label>
                        <select id="startHour">
                            <option value="00" selected>00:00</option>
                            <option value="06">06:00</option>
                            <option value="12">12:00</option>
                            <option value="18">18:00</option>
                        </select>
                    </div>
                </div>
                <div class="form-row">
                    <div class="form-group">
                        <label>模拟结束日期</label>
                        <input type="date" id="endDate" value="2025-04-04">
                    </div>
                    <div class="form-group">
                        <label>结束时间 (UTC)</label>
                        <select id="endHour">
                            <option value="00" selected>00:00</option>
                            <option value="06">06:00</option>
                            <option value="12">12:00</option>
                            <option value="18">18:00</option>
                        </select>
                    </div>
                </div>
                <div class="form-row">
                    <div class="form-group">
                        <label>区域中心纬度 (ref_lat)</label>
                        <input type="number" id="refLat" step="0.001" value="32.048">
                    </div>
                    <div class="form-group">
                        <label>区域中心经度 (ref_lon)</label>
                        <input type="number" id="refLon" step="0.001" value="118.825">
                    </div>
                </div>
                <div style="margin-bottom:12px;">
                    <label style="display:block;font-size:13px;font-weight:600;margin-bottom:4px;color:#555;">📍 点击地图选择区域中心</label>
                    <div id="pickMap">地图加载中...</div>
                    <div class="coord-hint">
                        <span>WGS84 纬度: <b id="mapLat">32.048</b></span>
                        <span>WGS84 经度: <b id="mapLng">118.825</b></span>
                    </div>
                </div>
                <!-- 区域设置 -->
                <div class="form-row">
                    <div class="form-group">
                        <label>嵌套层数</label>
                        <select id="maxDom" onchange="onDomainChange()">
                            <option value="1">1 层</option>
                            <option value="2" selected>2 层</option>
                            <option value="3">3 层</option>
                            <option value="4">4 层</option>
                        </select>
                    </div>
                    <div class="form-group">
                        <label>最内层分辨率</label>
                        <select id="innermostDx" onchange="onDomainChange()">
                            <option value="1000">1000m (1km)</option>
                            <option value="2000">2000m (2km)</option>
                            <option value="3000" selected>3000m (3km)</option>
                            <option value="5000">5000m (5km)</option>
                        </select>
                    </div>
                    <div class="form-group">
                        <label>嵌套比</label>
                        <select id="gridRatio" onchange="onDomainChange()">
                            <option value="3" selected>3</option>
                            <option value="5">5</option>
                        </select>
                    </div>
                </div>
                <div class="domain-preview" id="domainPreview">
                    <strong>📐 网格预览</strong>
                    <table id="domainTable"></table>
                    <div id="cflInfo" style="margin-top:6px;font-size:12px;"></div>
                </div>
                <!-- 数据源选择 -->
                <div class="form-row">
                    <div class="form-group">
                        <label>输入数据源</label>
                        <select id="dataSource" onchange="onDataSourceChange()">
                            <option value="era5">ERA5 (再分析，推荐历史模拟)</option>
                            <option value="gfs">GFS (预报，推荐近实时模拟)</option>
                        </select>
                    </div>
                </div>
                <!-- 物理参数方案 -->
                <div class="form-row">
                    <div class="form-group">
                        <label>物理参数方案</label>
                        <select id="physicsPreset" onchange="onPresetChange()">
                            <option value="默认通用">默认通用</option>
                            <option value="热带对流">热带对流</option>
                            <option value="冬季降雪">冬季降雪</option>
                            <option value="城市热岛">城市热岛</option>
                            <option value="集合预报快速">集合预报快速</option>
                        </select>
                    </div>
                    <div class="form-group" style="display:flex;align-items:flex-end;">
                        <button type="button" class="btn btn-secondary" onclick="toggleExpertPanel()" id="expertToggle" style="width:auto;">展开专家面板 ▸</button>
                    </div>
                </div>
                <!-- 专家面板 -->
                <div class="expert-panel" id="expertPanel" style="display:none;">
                    <div class="section-title">物理参数详细设置</div>
                    <div class="form-row">
                        <div class="form-group" id="fg_mp_physics"><label>微物理 (mp_physics)</label><select id="mp_physics" onchange="onExpertChange()"></select></div>
                        <div class="form-group" id="fg_cu_physics"><label>积云对流 (cu_physics)</label><select id="cu_physics" onchange="onExpertChange()"></select></div>
                    </div>
                    <div class="form-row">
                        <div class="form-group" id="fg_ra_lw_physics"><label>长波辐射 (ra_lw_physics)</label><select id="ra_lw_physics" onchange="onExpertChange()"></select></div>
                        <div class="form-group" id="fg_ra_sw_physics"><label>短波辐射 (ra_sw_physics)</label><select id="ra_sw_physics" onchange="onExpertChange()"></select></div>
                    </div>
                    <div class="form-row">
                        <div class="form-group" id="fg_bl_pbl_physics"><label>边界层 (bl_pbl_physics)</label><select id="bl_pbl_physics" onchange="onExpertChange()"></select></div>
                        <div class="form-group" id="fg_sf_sfclay_physics"><label>近地层 (sf_sfclay_physics) ⚡联动</label><select id="sf_sfclay_physics" onchange="onExpertChange()"></select></div>
                    </div>
                    <div class="form-row">
                        <div class="form-group" id="fg_sf_surface_physics"><label>陆面过程 (sf_surface_physics)</label><select id="sf_surface_physics" onchange="onExpertChange()"></select></div>
                        <div class="form-group" id="fg_sf_urban_physics"><label>城市冠层 (sf_urban_physics)</label><select id="sf_urban_physics" onchange="onExpertChange()"></select></div>
                    </div>
                    <div class="form-row">
                        <div class="form-group" id="fg_num_soil_layers"><label>土壤层数</label><select id="num_soil_layers" onchange="onExpertChange()"></select></div>
                        <div class="form-group" id="fg_num_land_cat"><label>土地类型数</label><select id="num_land_cat" onchange="onExpertChange()"></select></div>
                    </div>
                    <div class="form-row">
                        <div class="form-group" id="fg_radt"><label>辐射间隔 (radt, 分钟)</label><select id="radt" onchange="onExpertChange()"></select></div>
                        <div class="form-group" id="fg_num_metgrid_levels"><label>垂直层数 (num_metgrid_levels)</label><select id="num_metgrid_levels" onchange="onExpertChange()"><option value="38">38 (ERA5)</option><option value="34">34 (GFS)</option></select></div>
                    </div>
                    <div class="compat-warning" id="compatWarning"></div>
                </div>
            </form>
            <div class="actions">
                <button class="btn btn-primary" onclick="submitTask()">提交任务</button>
                <span class="hint">默认参数使用本地已有数据，修改参数后将提交到超算</span>
            </div>
        </div>

        <!-- 状态面板 -->
        <div class="card status-panel" id="statusPanel">
            <h2>任务进度</h2>
            <div id="taskId" style="font-size:12px;color:#999;margin-bottom:8px;"></div>
            <ul class="steps" id="steps">
                <li id="step_check"><span class="step-icon">⏳</span><div><div class="step-label">检查参数</div></div></li>
                <li id="step_local"><span class="step-icon">⏳</span><div><div class="step-label">本地处理</div></div></li>
                <li id="step_password"><span class="step-icon">⏳</span><div><div class="step-label">等待超算认证</div></div></li>
                <li id="step_transfer"><span class="step-icon">⏳</span><div><div class="step-label">传输脚本到超算</div></div></li>
                <li id="step_hpc_run"><span class="step-icon">⏳</span><div><div class="step-label">WRF 模拟运行中</div><div class="step-log" id="hpcLog"></div></div></li>
                <li id="step_download"><span class="step-icon">⏳</span><div><div class="step-label">下载结果数据</div></div></li>
                <li id="step_viz"><span class="step-icon">⏳</span><div><div class="step-label">生成可视化</div></div></li>
            </ul>
            <!-- 实时日志终端 -->
            <div class="terminal" id="taskTerminal">
                <div id="terminalContent"></div>
            </div>
            <div id="submitError" style="color:#c62828;background:#ffebee;padding:10px 14px;border-radius:6px;margin-top:12px;font-size:14px;display:none;"></div>
        </div>
    </div>

    <div class="sidebar">
        <div class="card">
            <h2>历史任务</h2>
            <div id="historyList"><div class="hist-empty">加载中...</div></div>
        </div>
    </div>
</div>

<!-- 密码模态框 -->
<div class="modal-overlay" id="passwordModal">
    <div class="modal">
        <h3>🔐 超算认证</h3>
        <p>请输入超算 <strong>chaosuan (202.195.239.23)</strong> 的登录密码：</p>
        <input type="password" id="hpcPassword" placeholder="输入超算密码" onkeydown="if(event.key==='Enter') confirmPassword()">
        <div class="modal-actions">
            <button class="btn btn-secondary" onclick="cancelPassword()">取消</button>
            <button class="btn btn-primary" onclick="confirmPassword()">确认</button>
        </div>
    </div>
</div>

<script src="https://api.map.baidu.com/api?v=3.0&ak={{ api_key }}"></script>
<script>
let currentTaskId = null;
let hpcPasswordCallback = null;
let pickMap = null;
let pickMarker = null;
let extentOverlay = null;
let bmapReady = false;

// 物理参数预设 (前端同步后端 PHYSICS_PRESETS)
const PHYSICS_PRESETS_JS = {
    "默认通用": {mp_physics:8,cu_physics:0,ra_lw_physics:4,ra_sw_physics:4,bl_pbl_physics:1,sf_sfclay_physics:1,sf_surface_physics:2,sf_urban_physics:0,num_soil_layers:4,num_land_cat:21,radt:5},
    "热带对流": {mp_physics:6,cu_physics:5,ra_lw_physics:4,ra_sw_physics:4,bl_pbl_physics:1,sf_sfclay_physics:1,sf_surface_physics:2,sf_urban_physics:0,num_soil_layers:4,num_land_cat:21,radt:5},
    "冬季降雪": {mp_physics:16,cu_physics:0,ra_lw_physics:4,ra_sw_physics:4,bl_pbl_physics:2,sf_sfclay_physics:2,sf_surface_physics:2,sf_urban_physics:0,num_soil_layers:4,num_land_cat:21,radt:5},
    "城市热岛": {mp_physics:8,cu_physics:0,ra_lw_physics:4,ra_sw_physics:4,bl_pbl_physics:7,sf_sfclay_physics:7,sf_surface_physics:4,sf_urban_physics:1,num_soil_layers:4,num_land_cat:21,radt:5},
    "集合预报快速": {mp_physics:3,cu_physics:1,ra_lw_physics:1,ra_sw_physics:1,bl_pbl_physics:1,sf_sfclay_physics:1,sf_surface_physics:2,sf_urban_physics:0,num_soil_layers:4,num_land_cat:21,radt:10},
};

// 物理参数选项标签
const PHYSICS_OPTIONS_JS = {
    mp_physics: {3:'WSM3',6:'WSM6',8:'Thompson(推荐)',10:'Morrison',16:'WDM6',28:'Thompson aerosol'},
    cu_physics: {0:'关闭',1:'Kain-Fritsch',2:'BMJ',5:'Grell-3D',6:'Tiedtke'},
    ra_lw_physics: {1:'RRTM',4:'RRTMG(推荐)',24:'New Goddard'},
    ra_sw_physics: {1:'Dudhia',4:'RRTMG(推荐)',24:'New Goddard'},
    bl_pbl_physics: {1:'YSU',2:'MYJ',5:'MYNN2',6:'MYNN3',7:'ACM2'},
    sf_sfclay_physics: {1:'revMM5',2:'Eta',5:'MYNN',7:'Pleim-Xiu'},
    sf_surface_physics: {2:'Noah',3:'RUC',4:'Noah-MP'},
    sf_urban_physics: {0:'关闭',1:'UCM',2:'BEP',3:'BEM'},
    num_soil_layers: {4:'4',6:'6',9:'9'},
    num_land_cat: {21:'21 MODIS',20:'20 MODIS旧',24:'24 USGS'},
    radt: {5:'5',10:'10',15:'15',30:'30'},
};

// 兼容性校验规则
const COMPAT_RULES_JS = [
    ['bl_pbl_physics',1,'sf_sfclay_physics',[1]],
    ['bl_pbl_physics',2,'sf_sfclay_physics',[2]],
    ['bl_pbl_physics',5,'sf_sfclay_physics',[5]],
    ['bl_pbl_physics',6,'sf_sfclay_physics',[5]],
    ['bl_pbl_physics',7,'sf_sfclay_physics',[7]],
    ['sf_surface_physics',4,'num_land_cat',[21]],
    ['sf_urban_physics',1,'sf_surface_physics',[2,4]],
];

// 专家面板展开状态
let expertExpanded = false;

// 初始化专家面板下拉选项
function initExpertPanel() {
    const physKeys = ['mp_physics','cu_physics','ra_lw_physics','ra_sw_physics','bl_pbl_physics','sf_sfclay_physics','sf_surface_physics','sf_urban_physics','num_soil_layers','num_land_cat','radt'];
    physKeys.forEach(key => {
        const sel = document.getElementById(key);
        if (!sel || !PHYSICS_OPTIONS_JS[key]) return;
        sel.innerHTML = Object.entries(PHYSICS_OPTIONS_JS[key]).map(([v,label]) => `<option value="${v}">${v} - ${label}</option>`).join('');
    });
    // 加载默认预设
    onPresetChange();
}

// 选择预设
function onPresetChange() {
    const preset = document.getElementById('physicsPreset').value;
    const vals = PHYSICS_PRESETS_JS[preset];
    if (!vals) return;
    Object.entries(vals).forEach(([k,v]) => {
        const sel = document.getElementById(k);
        if (sel) sel.value = v;
    });
    validateCompat();
}

// 切换专家面板
function toggleExpertPanel() {
    expertExpanded = !expertExpanded;
    const panel = document.getElementById('expertPanel');
    const btn = document.getElementById('expertToggle');
    if (expertExpanded) {
        panel.style.display = 'block';
        btn.textContent = '收起专家面板 ▾';
    } else {
        panel.style.display = 'none';
        btn.textContent = '展开专家面板 ▸';
    }
}

// 专家参数变更
function onExpertChange() {
    document.getElementById('physicsPreset').value = '';
    validateCompat();
}

// 校验兼容性
function validateCompat() {
    const warning = document.getElementById('compatWarning');
    const warnings = [];
    // 清除所有高亮
    document.querySelectorAll('.param-incompat').forEach(el => el.classList.remove('param-incompat'));
    COMPAT_RULES_JS.forEach(([condField, condVal, restrictField, allowed]) => {
        const condEl = document.getElementById(condField);
        const restrictEl = document.getElementById(restrictField);
        if (!condEl || !restrictEl) return;
        if (parseInt(condEl.value) === condVal && !allowed.includes(parseInt(restrictEl.value))) {
            const fg = document.getElementById('fg_' + restrictField);
            if (fg) fg.classList.add('param-incompat');
            const rLabel = PHYSICS_OPTIONS_JS[restrictField] ? PHYSICS_OPTIONS_JS[restrictField][allowed[0]] || allowed[0] : allowed[0];
            warnings.push(`${condField}=${condVal} 必须配合 ${restrictField}=${allowed.join('/')}`);
        }
    });
    if (warnings.length > 0) {
        warning.textContent = '⚠️ 兼容性警告: ' + warnings.join('; ');
        warning.classList.add('show');
    } else {
        warning.classList.remove('show');
    }
}

// 数据源变更联动
function onDataSourceChange() {
    const ds = document.getElementById('dataSource').value;
    if (ds === 'gfs') {
        document.getElementById('num_metgrid_levels').value = '34';
    } else {
        document.getElementById('num_metgrid_levels').value = '38';
    }
}

// CD-based 域名计算 (前端 JS 实现，与 domain_utils.py 同步)
function computeAllDomains() {
    const maxDom = parseInt(document.getElementById('maxDom').value);
    const innermostDx = parseInt(document.getElementById('innermostDx').value);
    const gridRatio = parseInt(document.getElementById('gridRatio').value);
    const padding = 10;
    const innermost = maxDom - 1;
    const domains = new Array(maxDom).fill(null);
    // 最内层默认网格数
    domains[innermost] = {dx: innermostDx, e_we: 51, e_sn: 41};
    // 从内向外推算
    for (let k = innermost - 1; k >= 0; k--) {
        const child = domains[k + 1];
        const parentDx = child.dx * gridRatio;
        const childHalfEW = (child.e_we - 1) * child.dx / 2;
        const childHalfNS = (child.e_sn - 1) * child.dx / 2;
        const parentHalfEW = childHalfEW + padding * parentDx;
        const parentHalfNS = childHalfNS + padding * parentDx;
        domains[k] = {
            dx: parentDx,
            e_we: Math.floor(2 * parentHalfEW / parentDx) + 1,
            e_sn: Math.floor(2 * parentHalfNS / parentDx) + 1,
        };
    }
    // 填充显示信息
    domains.forEach((d, i) => {
        d.level = i + 1;
        d.approxEW = ((d.e_we - 1) * d.dx / 1000).toFixed(1);
        d.approxNS = ((d.e_sn - 1) * d.dx / 1000).toFixed(1);
        if (i > 0) {
            d.iParentStart = padding + 1;
            d.jParentStart = padding + 1;
        } else {
            d.iParentStart = 1;
            d.jParentStart = 1;
        }
    });
    return domains;
}

// 域名变更时更新预览
function onDomainChange() {
    const domains = computeAllDomains();
    const table = document.getElementById('domainTable');
    let html = '<tr><th>层级</th><th>dx (m)</th><th>e_we×e_sn</th><th>约覆盖范围</th></tr>';
    domains.forEach(d => {
        html += `<tr><td>D0${d.level}</td><td>${d.dx}</td><td>${d.e_we}×${d.e_sn}</td><td>≈${d.approxEW}×${d.approxNS} km</td></tr>`;
    });
    table.innerHTML = html;

    // CFL 信息
    const outerDx = domains[0].dx;
    const timeStep = 5 * (outerDx / 1000);
    const cflInfo = document.getElementById('cflInfo');
    if (timeStep <= 6 * (outerDx / 1000)) {
        cflInfo.innerHTML = `<span class="cfl-ok">✓ CFL: time_step=${timeStep}s ≤ 6×${outerDx/1000}km=${6*outerDx/1000}s</span>`;
    } else {
        cflInfo.innerHTML = `<span class="cfl-warn">⚠ CFL: time_step=${timeStep}s > 6×${outerDx/1000}km=${6*outerDx/1000}s</span>`;
    }

    // 更新地图矩形 (需要地图已加载)
    if (pickMap) {
        updateDomainRect();
    }
}

// 根据域名参数更新地图上的矩形
function updateDomainRect() {
    if (!pickMap) return;
    const domains = computeAllDomains();
    const innerDom = domains[domains.length - 1];
    const lat = parseFloat(document.getElementById('refLat').value) || 32.048;
    const lng = parseFloat(document.getElementById('refLon').value) || 118.825;
    const cosLat = Math.cos(lat * Math.PI / 180);
    const METERS_PER_DEG = 111320;
    const halfEW = (innerDom.e_we - 1) * innerDom.dx / 2;
    const halfNS = (innerDom.e_sn - 1) * innerDom.dx / 2;
    const dLng = halfEW / (METERS_PER_DEG * cosLat);
    const dLat = halfNS / METERS_PER_DEG;
    // 计算四个角
    const corners = [
        [lng - dLng, lat - dLat],
        [lng + dLng, lat - dLat],
        [lng + dLng, lat + dLat],
        [lng - dLng, lat + dLat],
    ];
    // 转换到 BD09
    const bdCorners = corners.map(([lo, la]) => {
        const bd = wgs84ToBd09(lo, la);
        return new BMap.Point(bd.lng, bd.lat);
    });
    // 重绘
    if (extentOverlay) pickMap.removeOverlay(extentOverlay);
    extentOverlay = new BMap.Polygon(bdCorners, {
        strokeColor: '#e53935', strokeWeight: 2, strokeOpacity: 0.8,
        strokeStyle: 'dashed', fillColor: '#e53935', fillOpacity: 0.08,
    });
    pickMap.addOverlay(extentOverlay);
}

// 初始化域名预览
function initDomainPreview() {
    onDomainChange();
}

// 等待百度地图 JS 就绪
function whenBMapReady() {
    return new Promise(resolve => {
        if (typeof BMap !== 'undefined') { resolve(); return; }
        const t = setInterval(() => { if (typeof BMap !== 'undefined') { clearInterval(t); resolve(); } }, 50);
    });
}

// 火星坐标系 (GCJ02) 偏移算法
function marsDelta(lat, lng) {
    const a = 6378245.0, ee = 0.00669342162296594323;
    function tLat(x, y) {
        let r = -100 + 2*x + 3*y + 0.2*y*y + 0.1*x*y + 0.2*Math.sqrt(Math.abs(x));
        r += (20*Math.sin(6*x*Math.PI) + 20*Math.sin(2*x*Math.PI)) * 2/3;
        r += (20*Math.sin(y*Math.PI) + 40*Math.sin(y/3*Math.PI)) * 2/3;
        r += (160*Math.sin(y/12*Math.PI) + 320*Math.sin(y*Math.PI/30)) * 2/3;
        return r;
    }
    function tLng(x, y) {
        let r = 300 + x + 2*y + 0.1*x*x + 0.1*x*y + 0.1*Math.sqrt(Math.abs(x));
        r += (20*Math.sin(6*x*Math.PI) + 20*Math.sin(2*x*Math.PI)) * 2/3;
        r += (20*Math.sin(x*Math.PI) + 40*Math.sin(x/3*Math.PI)) * 2/3;
        r += (150*Math.sin(x/12*Math.PI) + 300*Math.sin(x/30*Math.PI)) * 2/3;
        return r;
    }
    const dLat = tLat(lng - 105, lat - 35), dLng = tLng(lng - 105, lat - 35);
    const rad = lat / 180 * Math.PI, magic = 1 - ee * Math.sin(rad) * Math.sin(rad);
    const sqrtM = Math.sqrt(magic);
    return { lat: dLat * 180 / ((a*(1-ee)) / (magic*sqrtM) * Math.PI),
             lng: dLng * 180 / (a / sqrtM * Math.cos(rad) * Math.PI) };
}

function wgs84ToGcj02(lng, lat) {
    const d = marsDelta(lat, lng);
    return [lng + d.lng, lat + d.lat];
}

function gcj02ToWgs84(lng, lat) {
    const d = marsDelta(lat, lng);
    return [lng - d.lng, lat - d.lat];
}

// BD09 -> WGS84 (百度地图点击坐标 -> WRF 模型坐标)
function bd09ToWgs84(lng, lat) {
    const x_pi = Math.PI * 3000 / 180;
    const x = lng - 0.0065, y = lat - 0.006;
    const z = Math.sqrt(x*x + y*y) - 0.00002 * Math.sin(y * x_pi);
    const theta = Math.atan2(y, x) - 0.000003 * Math.cos(x * x_pi);
    return gcj02ToWgs84(z * Math.cos(theta), z * Math.sin(theta));
}

// WGS84 -> BD09 (用于初始坐标在百度地图上定位)
function wgs84ToBd09(lng, lat) {
    const [gcjLng, gcjLat] = wgs84ToGcj02(lng, lat);
    const x_pi = Math.PI * 3000 / 180;
    const z = Math.sqrt(gcjLng*gcjLng + gcjLat*gcjLat) + 0.00002 * Math.sin(gcjLat * x_pi);
    const theta = Math.atan2(gcjLat, gcjLng) + 0.000003 * Math.cos(gcjLng * x_pi);
    return [z * Math.cos(theta) + 0.0065, z * Math.sin(theta) + 0.006];
}

// WRF 域尺寸 — 动态计算，使用 updateDomainRect() 替代硬编码
const METERS_PER_DEG = 111320;

// 画 / 更新 WRF 模拟区域范围矩形
function drawDomainExtent(wgsLng, wgsLat) {
    updateDomainRect();
}

async function initPickMap() {
    await whenBMapReady();
    pickMap = new BMap.Map('pickMap', { enableMapClick: true });

    // 初始坐标 (WGS84 -> BD09 用于地图显示)
    const wgsLat = parseFloat(document.getElementById('refLat').value) || 32.048;
    const wgsLng = parseFloat(document.getElementById('refLon').value) || 118.825;
    const [bdLng, bdLat] = wgs84ToBd09(wgsLng, wgsLat);

    pickMap.centerAndZoom(new BMap.Point(bdLng, bdLat), 11);
    pickMap.enableScrollWheelZoom(true);
    pickMap.addControl(new BMap.NavigationControl());

    pickMarker = new BMap.Marker(new BMap.Point(bdLng, bdLat), { enableDragging: true });
    pickMap.addOverlay(pickMarker);

    // 绘制矩形后立即自适应缩放，确保完整区域可见
    drawDomainExtent(wgsLng, wgsLat);
    fitRectToViewport(wgsLng, wgsLat);

    function fitRectToViewport(lng, lat) {
        const domains = computeAllDomains();
        const innerDom = domains[domains.length - 1];
        const cosLat = Math.cos(lat * Math.PI / 180);
        const halfEW = (innerDom.e_we - 1) * innerDom.dx / 2;
        const halfNS = (innerDom.e_sn - 1) * innerDom.dx / 2;
        const dLng = halfEW / (METERS_PER_DEG * cosLat);
        const dLat = halfNS / METERS_PER_DEG;
        // 矩形向外扩展 20% 作为边距
        const margin = 1.2;
        const corners = [
            new BMap.Point(wgs84ToBd09(lng - dLng * margin, lat + dLat * margin)[0],
                           wgs84ToBd09(lng - dLng * margin, lat + dLat * margin)[1]),
            new BMap.Point(wgs84ToBd09(lng + dLng * margin, lat - dLat * margin)[0],
                           wgs84ToBd09(lng + dLng * margin, lat - dLat * margin)[1]),
        ];
        pickMap.setViewport(corners);
    }

    function updateAll(newLng, newLat) {
        document.getElementById('refLat').value = newLat.toFixed(3);
        document.getElementById('refLon').value = newLng.toFixed(3);
        document.getElementById('mapLat').textContent = newLat.toFixed(3);
        document.getElementById('mapLng').textContent = newLng.toFixed(3);
        pickMarker.setPosition(new BMap.Point(wgs84ToBd09(newLng, newLat)[0], wgs84ToBd09(newLng, newLat)[1]));
        drawDomainExtent(newLng, newLat);
        fitRectToViewport(newLng, newLat);
    }

    // 点击地图选点
    pickMap.addEventListener('click', function(e) {
        const [wgsLng, wgsLat] = bd09ToWgs84(e.point.lng, e.point.lat);
        updateAll(wgsLng, wgsLat);
    });

    // 拖拽标记也更新
    pickMarker.addEventListener('dragend', function(e) {
        const [wgsLng, wgsLat] = bd09ToWgs84(e.point.lng, e.point.lat);
        updateAll(wgsLng, wgsLat);
    });

    // 手动输入变化时联动
    function onCoordInputChange() {
        const lat = parseFloat(document.getElementById('refLat').value);
        const lng = parseFloat(document.getElementById('refLon').value);
        if (isNaN(lat) || isNaN(lng)) return;
        const [bdLng, bdLat] = wgs84ToBd09(lng, lat);
        pickMarker.setPosition(new BMap.Point(bdLng, bdLat));
        pickMap.panTo(new BMap.Point(bdLng, bdLat));
        document.getElementById('mapLat').textContent = lat.toFixed(3);
        document.getElementById('mapLng').textContent = lng.toFixed(3);
        drawDomainExtent(lng, lat);
        // 延迟一下让矩形先渲染再调整视口
        setTimeout(() => fitRectToViewport(lng, lat), 100);
    }
    document.getElementById('refLat').addEventListener('change', onCoordInputChange);
    document.getElementById('refLon').addEventListener('change', onCoordInputChange);
    document.getElementById('mapLat').textContent = wgsLat.toFixed(3);
    document.getElementById('mapLng').textContent = wgsLng.toFixed(3);
}

initPickMap();
initExpertPanel();
initDomainPreview();

function validateForm() {
    const lat = parseFloat(document.getElementById('refLat').value);
    const lon = parseFloat(document.getElementById('refLon').value);
    const startDate = document.getElementById('startDate').value;
    const endDate = document.getElementById('endDate').value;
    const startH = parseInt(document.getElementById('startHour').value);
    const endH = parseInt(document.getElementById('endHour').value);

    if (isNaN(lat) || lat < -90 || lat > 90) {
        alert('纬度无效，请输入 -90 ~ 90 之间的数值'); return false;
    }
    if (isNaN(lon) || lon < -180 || lon > 180) {
        alert('经度无效，请输入 -180 ~ 180 之间的数值'); return false;
    }
    if (!startDate || !endDate) {
        alert('请选择开始和结束日期'); return false;
    }
    const sh = isNaN(startH) ? 0 : startH;
    const eh = isNaN(endH) ? 0 : endH;
    const start = new Date(startDate + 'T' + String(sh).padStart(2,'0') + ':00:00');
    const end = new Date(endDate + 'T' + String(eh).padStart(2,'0') + ':00:00');
    if (isNaN(start.getTime()) || isNaN(end.getTime())) {
        alert('日期格式无效，请重新选择'); return false;
    }
    if (end <= start) {
        alert('结束时间必须晚于开始时间\n开始: ' + startDate + ' ' + String(sh).padStart(2,'0') + ':00\n结束: ' + endDate + ' ' + String(eh).padStart(2,'0') + ':00'); return false;
    }
    // 限制不超过 30 天
    const diffDays = (end - start) / (1000 * 60 * 60 * 24);
    if (diffDays > 30) {
        alert('模拟时间跨度不能超过 30 天（当前 ' + diffDays.toFixed(1) + ' 天）'); return false;
    }
    return true;
}

function submitTask() {
    if (!validateForm()) return;
    // 清除上一次的 session 状态
    sessionStorage.removeItem('activeTaskId');
    const params = {
        start_year: parseInt(document.getElementById('startDate').value.split('-')[0]),
        start_month: parseInt(document.getElementById('startDate').value.split('-')[1]),
        start_day: parseInt(document.getElementById('startDate').value.split('-')[2]),
        start_hour: parseInt(document.getElementById('startHour').value),
        end_year: parseInt(document.getElementById('endDate').value.split('-')[0]),
        end_month: parseInt(document.getElementById('endDate').value.split('-')[1]),
        end_day: parseInt(document.getElementById('endDate').value.split('-')[2]),
        end_hour: parseInt(document.getElementById('endHour').value),
        ref_lat: parseFloat(document.getElementById('refLat').value),
        ref_lon: parseFloat(document.getElementById('refLon').value),
    };

    // 追加数据源参数
    params.data_source = document.getElementById('dataSource').value;

    // 追加物理参数
    const physPreset = document.getElementById('physicsPreset').value;
    if (physPreset && PHYSICS_PRESETS_JS[physPreset]) {
        params.physics_preset = physPreset;
    }
    // 无论是否展开专家面板，都发送所有物理参数
    const physKeys = ['mp_physics','cu_physics','ra_lw_physics','ra_sw_physics','bl_pbl_physics','sf_sfclay_physics','sf_surface_physics','sf_urban_physics','num_soil_layers','num_land_cat','radt','num_metgrid_levels'];
    physKeys.forEach(k => {
        const el = document.getElementById(k);
        if (el) params[k] = parseInt(el.value);
    });

    // 追加域名参数
    const domains = computeAllDomains();
    params.max_dom = domains.length;
    params.grid_ratio = parseInt(document.getElementById('gridRatio').value);
    domains.forEach((d, i) => {
        const lvl = i + 1;
        params['dx_d0' + lvl] = d.dx;
        params['dy_d0' + lvl] = d.dx;
        params['e_we_d0' + lvl] = d.e_we;
        params['e_sn_d0' + lvl] = d.e_sn;
        if (i > 0) {
            params['i_parent_start'] = d.iParentStart;
            params['j_parent_start'] = d.jParentStart;
        }
    });

    resetSteps();
    document.getElementById('statusPanel').classList.add('active');
    // 显示错误信息区域
    let errEl = document.getElementById('submitError');
    if (!errEl) {
        errEl = document.createElement('div');
        errEl.id = 'submitError';
        errEl.style.cssText = 'color:#c62828;background:#ffebee;padding:10px 14px;border-radius:6px;margin-top:12px;font-size:14px;display:none;';
        document.getElementById('statusPanel').appendChild(errEl);
    }
    errEl.style.display = 'none';

    fetch('/submit', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(params),
    })
    .then(r => {
        if (!r.ok) return r.json().then(d => { throw new Error(d.error || '请求失败'); });
        return r.json();
    })
    .then(data => {
        if (data.error) { showSubmitError(data.error); return; }
        currentTaskId = data.task_id;
        document.getElementById('taskId').textContent = '任务: ' + currentTaskId;
        if (data.needs_password) {
            askPassword(() => {
                fetch('/password', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ task_id: currentTaskId, password: window._hpcPassword }),
                }).then(r => {
                    if (!r.ok) return r.json().then(d => { throw new Error(d.error || '提交密码失败'); });
                    return r.json();
                }).then(d => {
                    if (d.error) { showSubmitError(d.error); return; }
                    startPolling(currentTaskId);
                }).catch(e => showSubmitError(e.message));
            });
        } else {
            startPolling(currentTaskId);
        }
    })
    .catch(e => showSubmitError(e.message));
}

function showSubmitError(msg) {
    const el = document.getElementById('submitError');
    if (el) { el.textContent = ' ' + msg; el.style.display = 'block'; }
}

function askPassword(callback) {
    hpcPasswordCallback = callback;
    document.getElementById('passwordModal').classList.add('active');
    document.getElementById('hpcPassword').value = '';
    setTimeout(() => document.getElementById('hpcPassword').focus(), 100);
}

function confirmPassword() {
    const pwd = document.getElementById('hpcPassword').value;
    if (!pwd) { alert('请输入密码'); return; }
    window._hpcPassword = pwd;
    document.getElementById('passwordModal').classList.remove('active');
    if (hpcPasswordCallback) hpcPasswordCallback();
    hpcPasswordCallback = null;
}

function cancelPassword() {
    document.getElementById('passwordModal').classList.remove('active');
    hpcPasswordCallback = null;
    if (currentTaskId) {
        fetch('/cancel/' + currentTaskId, { method: 'POST' });
    }
}

function startPolling(taskId, isRestore) {
    // 持久化到 sessionStorage，页面刷新或返回时可恢复
    sessionStorage.setItem('activeTaskId', taskId);

    const evtSource = new EventSource('/stream/' + taskId);
    evtSource.onmessage = function(e) {
        const data = JSON.parse(e.data);
        updateSteps(data);
        if (data.status === 'done' || data.status === 'error') {
            evtSource.close();
            sessionStorage.removeItem('activeTaskId');
            if (data.status === 'done' && data.viz_url) {
                showCompletedState(data.viz_url);
                if (!isRestore) {
                    // 新提交：新标签页打开可视化，主页面保留进度面板
                    window.open(data.viz_url, '_blank');
                }
            } else if (data.status === 'error') {
                showSubmitError(data.error || '任务执行失败');
            }
        }
    };
    evtSource.onerror = function() {
        // SSE 连接异常（如任务不存在），清除恢复状态
        evtSource.close();
        sessionStorage.removeItem('activeTaskId');
        document.getElementById('statusPanel').classList.remove('active');
    };
}

function showCompletedState(vizUrl) {
    // 在状态面板显示已完成信息和查看链接
    resetSteps();
    document.querySelectorAll('.steps li').forEach(el => {
        el.classList.add('done');
        el.querySelector('.step-icon').textContent = '✅';
    });
    document.getElementById('hpcLog').textContent = '任务已完成';
    // 如果还没显示面板就显示
    document.getElementById('statusPanel').classList.add('active');
    // 添加查看按钮
    const panel = document.getElementById('statusPanel');
    let doneBtn = document.getElementById('doneViewBtn');
    if (!doneBtn) {
        doneBtn = document.createElement('button');
        doneBtn.id = 'doneViewBtn';
        doneBtn.className = 'btn btn-primary';
        doneBtn.style.cssText = 'margin-top:12px;';
        doneBtn.textContent = '查看可视化结果';
        doneBtn.onclick = function() { window.open(vizUrl, '_blank'); };
        panel.appendChild(doneBtn);
    }
    doneBtn.onclick = function() { window.open(vizUrl, '_blank'); };
}

function updateSteps(data) {
    const stepIds = ['step_check', 'step_local', 'step_password', 'step_transfer', 'step_hpc_run', 'step_download', 'step_viz'];
    stepIds.forEach((id, i) => {
        const el = document.getElementById(id);
        el.classList.remove('active', 'done', 'error');
        const icon = el.querySelector('.step-icon');
        if (i < data.current_step) { el.classList.add('done'); icon.textContent = '✅'; }
        else if (i === data.current_step) { el.classList.add('active'); }
    });
    if (data.log) document.getElementById('hpcLog').textContent = data.log;

    // 更新终端日志
    const term = document.getElementById('taskTerminal');
    const tc = document.getElementById('terminalContent');
    if (data.logs && data.logs.length > 0) {
        term.style.display = 'block';
        let html = '';
        data.logs.forEach(l => {
            const text = l.text || '';
            let cls = 'log-line';
            if (text.startsWith('  $') || text.startsWith('[命令]')) cls += ' log-cmd';
            else if (text.startsWith('[成功]') || text.includes('✓')) cls += ' log-ok';
            else if (text.startsWith('[错误]') || text.includes('✗') || text.includes('!')) cls += ' log-err';
            else if (text.startsWith('[轮询]') || text.startsWith('  >')) cls += ' log-warn';
            html += '<div class="' + cls + '"><span class="log-time">' + l.time + '</span> ' + escapeHtml(text) + '</div>';
        });
        tc.innerHTML = html;
        term.scrollTop = term.scrollHeight;
    }
}

function escapeHtml(s) {
    return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

function resetSteps() {
    document.querySelectorAll('.steps li').forEach(el => {
        el.classList.remove('active', 'done', 'error');
        el.querySelector('.step-icon').textContent = '⏳';
    });
}

// 加载历史任务列表
async function loadHistory() {
    const el = document.getElementById('historyList');
    try {
        const r = await fetch('/api/history');
        if (!r.ok) throw new Error('加载失败');
        const items = await r.json();
        if (!items || items.length === 0) {
            el.innerHTML = '<div class="hist-empty">暂无历史任务</div>';
            return;
        }
        let html = '';
        items.forEach(item => {
            const startStr = item.start.slice(0,4)+'-'+item.start.slice(4,6)+'-'+item.start.slice(6,8);
            const endStr = item.end.slice(0,4)+'-'+item.end.slice(4,6)+'-'+item.end.slice(6,8);
            const href = item.view_url || '#';
            const clickAction = item.view_url
                ? 'window.open(\''+href+'\',\'_blank\')'
                : 'generateViz(this,\''+item.dir_name+'\',\''+item.start+'\',\''+item.end+'\',\''+item.lat+'\',\''+item.lon+'\',\''+item.sig+'\')';
            html += '<div class="hist-item" onclick="'+clickAction+'">'
                + '<div class="h-date">' + startStr + ' ~ ' + endStr + '</div>'
                + '<div class="h-coord">' + item.lat + ', ' + item.lon
                + (item.wrfout_count > 0 ? ' &nbsp; ' + item.wrfout_count + ' 个文件' : '')
                + '</div>'
                + '<div>' + (item.has_viz
                    ? '<span class="h-status ok">查看可视化</span>'
                    : '<span class="h-status wait">生成可视化...</span>')
                + '</div></div>';
        });
        el.innerHTML = html;
    } catch(e) {
        el.innerHTML = '<div class="hist-empty">加载失败</div>';
    }
}

async function generateViz(el, dirName, start, end, lat, lon, sig) {
    el.style.opacity = '0.6';
    el.querySelector('.h-status').textContent = '生成中...';
    try {
        const r = await fetch('/api/generate-viz', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({dir_name: dirName, start: start, end: end, lat: parseFloat(lat), lon: parseFloat(lon), sig: sig}),
        });
        const data = await r.json();
        if (data.view_url) {
            el.onclick = function(){ window.open(data.view_url, '_blank'); };
            el.style.opacity = '1';
            el.querySelector('.h-status').textContent = '查看可视化';
            el.querySelector('.h-status').className = 'h-status ok';
        } else {
            throw new Error(data.error || '生成失败');
        }
    } catch(e) {
        el.style.opacity = '1';
        el.querySelector('.h-status').textContent = '生成失败，点击重试';
    }
}

// 页面加载：加载历史 + 恢复活跃任务状态
// 使用 pageshow（而非 DOMContentLoaded）以兼容浏览器 bfcache 返回
window.addEventListener('pageshow', function(event) {
    loadHistory();

    const savedTaskId = sessionStorage.getItem('activeTaskId');
    if (savedTaskId) {
        currentTaskId = savedTaskId;
        document.getElementById('statusPanel').classList.add('active');
        document.getElementById('taskId').textContent = '任务: ' + savedTaskId;
        // isRestore=true：仅在 event.persisted（bfcache 恢复）时跳过自动跳转
        startPolling(savedTaskId, event.persisted);
    }
});
</script>
</body>
</html>"""


# === 工具函数 ===

def params_equal(a, b, keys=None):
    """比较两组参数是否一致"""
    if keys is None:
        keys = ["start_year", "start_month", "start_day", "start_hour",
                "end_year", "end_month", "end_day", "end_hour",
                "ref_lat", "ref_lon"]
    return all(a.get(k) == b.get(k) for k in keys)


def run_viz_export(viz_dir_name, start_dt=None, end_dt=None, wrfout_dir=None, ref_lat=None, ref_lon=None):
    """运行 wrfbaidumap.py 导出可视化数据为 JSON。
    可指定 start_dt / end_dt (datetime) 来只处理时间范围内的文件。
    wrfout_dir — 指定 wrfout 数据目录，默认为 WRFOUT_DIR。
    ref_lat / ref_lon — 记录原始参数到 params.json。"""
    from wrfbaidumap import WRFVisualizer

    if wrfout_dir is None:
        wrfout_dir = WRFOUT_DIR

    viz_dir = OUTPUT_DIR / "viz" / viz_dir_name
    os.makedirs(viz_dir, exist_ok=True)
    visualizer = WRFVisualizer()

    if start_dt and end_dt:
        filtered = []
        for f in sorted(Path(wrfout_dir).glob("wrfout_d02_*")):
            try:
                # 文件名: wrfout_d02_YYYY-MM-DD_HH:MM:SS
                ts = datetime.strptime(f.name[11:], "%Y-%m-%d_%H:%M:%S")
                if start_dt <= ts <= end_dt:
                    filtered.append(str(f))
            except (ValueError, IndexError):
                filtered.append(str(f))
        if not visualizer.process_multiple_files(filtered):
            raise RuntimeError("WRF 数据处理失败")
    else:
        if not visualizer.process_multiple_files(str(wrfout_dir)):
            raise RuntimeError("WRF 数据处理失败")

    result = visualizer.export_viz_data(str(viz_dir))
    if not result:
        raise RuntimeError("可视化数据导出失败")

    # 保存原始参数到 params.json（供历史 API 还原）
    try:
        params = {
            "ref_lat": ref_lat,
            "ref_lon": ref_lon,
            "start": start_dt.strftime("%Y%m%d%H") if start_dt else "",
            "end": end_dt.strftime("%Y%m%d%H") if end_dt else "",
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
    """根据参数生成 wrfout 子目录名（日期+经纬度）"""
    return f"{params['start_year']}{params['start_month']:02d}{params['start_day']:02d}" \
           f"_{params['end_year']}{params['end_month']:02d}{params['end_day']:02d}" \
           f"_lat{params['ref_lat']}_lon{params['ref_lon']}"


def wrfout_dir_for_params(params):
    """根据参数返回 wrfout 数据子目录"""
    return WRFOUT_DIR / wrfout_tag(params)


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
    expected = []
    cur = start
    while cur <= end:
        expected.append(f"wrfout_d02_{cur.strftime('%Y-%m-%d_%H:%M:%S')}")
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
                    wrfout_files = sorted(d.glob("wrfout_d02_*"))
                    if wrfout_files:
                        first_ts = _parse_wrfout_time(wrfout_files[0].name)
                        last_ts = _parse_wrfout_time(wrfout_files[-1].name)
                        if first_ts and last_ts:
                            if first_ts <= request_start and last_ts >= request_end:
                                return "wrfout", d.name

    return None, None


import base64 as b64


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
        """上传本地文件到超算（base64 编码 + heredoc 分块传输）。

        Returns:
            {"returncode": 0} 成功，{"returncode": 1, "stderr": msg} 失败。
        """
        local_path = Path(local_path)
        fname = local_path.name
        fsize = local_path.stat().st_size

        with open(local_path, "rb") as fh:
            encoded = b64.b64encode(fh.read()).decode("ascii")

        self._log(f"  ↑ 上传 {fname} → {self.HOST}:{remote_path} ({fsize} bytes)")

        if not self.is_alive:
            self._reconnect()

        return self._send_base64(encoded, remote_path, fname)

    def put_text_as_file(self, content, remote_path):
        """将 Python 字符串直接创建为超算上的文件（base64 编码）。

        Returns:
            {"returncode": 0} 成功，{"returncode": 1, "stderr": msg} 失败。
        """
        encoded = b64.b64encode(content.encode()).decode()
        fname = Path(remote_path).name

        self._log(f"  ↑ 创建文件 → {self.HOST}:{remote_path} ({len(content)} chars)")

        if not self.is_alive:
            self._reconnect()

        return self._send_base64(encoded, remote_path, fname)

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

    def _send_base64(self, encoded, remote_path, fname):
        """通过 heredoc 分块发送 base64 内容并在远端解码为文件。"""
        chunk_size = 128 * 1024
        chunks = [
            encoded[i : i + chunk_size]
            for i in range(0, len(encoded), chunk_size)
        ]
        marker = "___PUT_DONE_%s___" % uuid.uuid4().hex[:8]

        try:
            self._child.sendline(
                f"rm -f {remote_path} {remote_path}.b64; echo ___READY___"
            )
            self._child.expect_exact(
                ["___READY___", pexpect.EOF, pexpect.TIMEOUT], timeout=10
            )

            for i, chunk in enumerate(chunks):
                self._child.sendline(
                    f"cat >> {remote_path}.b64 << 'B64EOF'\n{chunk}\nB64EOF"
                )
                self._child.expect_exact(self.SHELL_PROMPTS, timeout=30)
                if i == 0 or i == len(chunks) - 1 or len(chunks) <= 3:
                    self._log(f"    chunk {i + 1}/{len(chunks)}")

            self._child.sendline(
                f"base64 -d {remote_path}.b64 > {remote_path} && rm {remote_path}.b64 && echo {marker}"
            )
            self._child.expect_exact(
                [marker, pexpect.EOF, pexpect.TIMEOUT], timeout=60
            )

            # 消费 marker 后的残留提示符
            self._wait_prompt(timeout=5)

            # 验证文件大小（marker 边界，_wait_prompt 会混入提示符文本）
            wc_marker = "___WC_%s___" % uuid.uuid4().hex[:8]
            self._child.sendline(
                f"stty -echo; wc -c < {remote_path}; echo {wc_marker}; stty echo"
            )
            self._child.expect_exact(
                [wc_marker, pexpect.EOF, pexpect.TIMEOUT], timeout=15
            )
            raw = (self._child.before or "").strip()
            m = re.search(r"(\d+)", raw)
            remote_size = m.group(1) if m else "?"
            self._log(f"  ✓ {fname} 传输完成 (远程 {remote_size} bytes)")
            return {"returncode": 0, "stderr": ""}
        except pexpect.TIMEOUT:
            self._log(f"  ✗ 上传超时: {fname}")
            return {"returncode": 1, "stderr": "上传超时"}

    def _wait_prompt(self, timeout=10):
        """等待 shell 提示符出现。返回 pexpect 匹配索引。"""
        return self._child.expect_exact(self.SHELL_PROMPTS, timeout=timeout)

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


def run_task(task_id, params, password=None):
    """执行任务的完整流程"""
    task = tasks[task_id]
    def _run():
        try:
            _execute_task(task_id, params, password)
        except Exception as e:
            with tasks_lock:
                tasks[task_id]["status"] = "error"
                tasks[task_id]["error"] = str(e)
    t = threading.Thread(target=_run, daemon=True)
    t.start()


def _execute_task(task_id, params, password):
    """实际执行逻辑"""
    task = tasks[task_id]

    # Step 0: 检查是否为默认参数（快速路径）
    is_default = params_equal(params, DEFAULT_PARAMS)

    if is_default and find_existing_viz():
        _update_step(task, 1, "local")
        task["viz_url"] = "/visualize/default"
        _finish_task(task)
        return

    _update_step(task, 1, "local")

    # 检查本地 wrfout 是否已覆盖请求的时间范围和区域
    covered, viz_name = local_wrfout_covers(params)
    if covered:
        if find_existing_viz(viz_name):
            task["viz_url"] = f"/visualize/{viz_name}"
            _finish_task(task)
            return
        _update_step(task, 6, "viz")
        start_dt, end_dt = params_to_dt_range(params)
        run_viz_export(viz_name, start_dt=start_dt, end_dt=end_dt,
                       wrfout_dir=wrfout_dir_for_params(params),
                       ref_lat=params['ref_lat'], ref_lon=params['ref_lon'])
        # 删除 wrfout 结果文件（已生成 viz，不再需要原始数据）
        _delete_wrfout(wrfout_dir_for_params(params))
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
        _update_step(task, 6, "viz")
        start_dt, end_dt = params_to_dt_range(params)
        wrfout_d = WRFOUT_DIR / cov_name
        run_viz_export(cov_name, start_dt=start_dt, end_dt=end_dt,
                       wrfout_dir=str(wrfout_d),
                       ref_lat=params['ref_lat'], ref_lon=params['ref_lon'])
        _delete_wrfout(wrfout_d)
        task["viz_url"] = f"/visualize/{cov_name}"
        _finish_task(task)
        return

    # 需要超算，等待密码
    if not password:
        _update_step(task, 2, "password", log="等待用户输入超算密码...")
        waited_for_pwd = 0
        for _ in range(300):  # 最多等 5 分钟
            time.sleep(1)
            waited_for_pwd += 1
            if waited_for_pwd % 10 == 0:  # 每 10 秒更新一次状态
                _update_step(task, 2, "password",
                             log=f"等待密码中... ({waited_for_pwd // 60}分{waited_for_pwd % 60}秒)")
            with tasks_lock:
                pwd = tasks[task_id].get("password")
            if pwd:
                password = pwd
                break
        else:
            raise RuntimeError("等待超算密码超时（5分钟）")
        _update_step(task, 2, "password", log="密码已接收，正在连接超算...")
        _append_log(task, "[系统] 密码已接收，正在连接超算 " + HPC_HOST + "...")

    # 创建日志回调并建立可复用的 SSH 会话
    log_cb = make_log_callback(task)
    hpc = HpcSession(password, log_callback=log_cb)

    try:
        _update_step(task, 3, "transfer", log="正在连接超算 " + HPC_HOST + "...")
        _append_log(task, f"[系统] 连接超算 {HPC_HOST} 中...")
        hpc.connect()

        # 上传 wrf.sh
        _update_step(task, 3, "transfer", log="传输 wrf.sh 到超算...")
        _append_log(task, f"[系统] 传输 wrf.sh → {HPC_HOST}:{HPC_REMOTE_DIR}/")
        result = hpc.put_file(WRF_SH, f"{HPC_REMOTE_DIR}/wrf.sh")
        if result["returncode"] != 0:
            _append_log(task, f"[错误] 传输 wrf.sh 失败")
            raise RuntimeError(f"传输 wrf.sh 失败: {result['stderr'][-300:]}")
        _append_log(task, "[成功] wrf.sh 传输完成")
        _update_step(task, 3, "transfer", log="脚本传输完成")

        # 在超算上执行 wrf.sh（非交互模式）
        _update_step(task, 4, "hpc_run", log="正在提交 WRF 模拟任务...")
        tag = f"{params['start_year']}{params['start_month']:02d}{params['start_day']:02d}_{params['end_year']}{params['end_month']:02d}{params['end_day']:02d}_lat{params['ref_lat']}_lon{params['ref_lon']}"

        start_script = (
            f"#!/bin/bash\n"
            f"cd {HPC_REMOTE_DIR}\n"
            f"export WRF_NONINTERACTIVE=true\n"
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
            f"export WRF_DATA_SOURCE={params.get('data_source', 'era5')}\n"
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
            f"export WRF_DX={params.get('dx_d01', 9000)}\n"
            f"export WRF_DX_D01={params.get('dx_d01', 9000)}\n"
            f"export WRF_DX_D02={params.get('dx_d02', 3000)}\n"
            f"export WRF_DY_D01={params.get('dy_d01', 9000)}\n"
            f"export WRF_DY_D02={params.get('dy_d02', 3000)}\n"
            f"export WRF_E_WE_D01={params.get('e_we_d01', 21)}\n"
            f"export WRF_E_WE_D02={params.get('e_we_d02', 31)}\n"
            f"export WRF_E_SN_D01={params.get('e_sn_d01', 19)}\n"
            f"export WRF_E_SN_D02={params.get('e_sn_d02', 25)}\n"
            f"export WRF_PARENT_GRID_RATIO={params.get('grid_ratio', 3)}\n"
            f"export WRF_PARENT_TIME_STEP_RATIO={params.get('grid_ratio', 3)}\n"
            f"export WRF_I_PARENT_START={params.get('i_parent_start', 6)}\n"
            f"export WRF_J_PARENT_START={params.get('j_parent_start', 6)}\n"
            f"bash wrf.sh </dev/null 2>&1 | tee wrf_run.log\n"
        )

        script_path = f"{HPC_REMOTE_DIR}/wrf_start_{tag}.sh"
        log_path = f"{HPC_REMOTE_DIR}/wrf_nohup_{tag}.log"

        _append_log(task, f"[系统] 在超算上创建启动脚本并提交 WRF...")
        _append_log(task, f"[命令] bash wrf.sh (开始 {params['start_year']}-{params['start_month']:02d}-{params['start_day']:02d} ~ {params['end_year']}-{params['end_month']:02d}-{params['end_day']:02d})")

        hpc.put_text_as_file(start_script, script_path)

        start_cmd = f"chmod +x {script_path} && nohup {script_path} > {log_path} 2>&1 & echo PID:$!"
        result = hpc.execute(start_cmd, timeout=60, check_exit_code=True)
        pid_match = re.search(r"PID:(\d+)", result["stdout"])
        pid = pid_match.group(1) if pid_match else ""
        if not pid or not pid.isdigit():
            _append_log(task, f"[错误] 未能获取有效 PID，stdout: {result['stdout'][:200]}")
            raise RuntimeError("WRF 启动失败：未能获取有效进程 PID")
        task["hpc_pid"] = pid
        _append_log(task, f"[成功] WRF 模拟已启动 (PID: {pid})")
        _update_step(task, 4, "hpc_run", log=f"WRF 模拟已启动 (PID: {pid})，等待运行完成...")

        # 轮询等待完成（复用同一 SSH 会话）
        wrf_work_dir = f"{HPC_REMOTE_DIR}/WRF_{tag}/run"
        max_wait = 7200
        waited = 0
        _append_log(task, f"[系统] 轮询等待 WRF 完成 (最长 {max_wait//3600} 小时)...")
        start_dt, end_dt = params_to_dt_range(params)
        expected_count = int((end_dt - start_dt).total_seconds() / 3600) + 1
        while waited < max_wait:
            time.sleep(60)
            waited += 60
            check_cmd = f"ls {wrf_work_dir}/wrfout_d02_* 2>/dev/null | wc -l"
            result = hpc.execute(check_cmd, timeout=30)
            count = result["stdout"].strip()
            _append_log(task, f"[轮询] 已等待 {waited//60} 分钟, wrfout_d02 文件数: {count}/{expected_count}")
            _update_step(task, 4, "hpc_run", log=f"已等待 {waited//60} 分钟, wrfout 文件数: {count}/{expected_count}")
            if count and int(count) >= expected_count:
                _append_log(task, f"[成功] WRF 运行完成")
                time.sleep(10)
                break

        if waited >= max_wait:
            raise RuntimeError("WRF 运行超时（2小时）")

        # 下载 wrfout 文件（复用同一 SSH 会话），按日期+经纬度保存子目录
        _update_step(task, 5, "download", log="正在获取文件列表...")
        _append_log(task, f"[系统] 获取 wrfout 文件列表...")
        local_out_dir = wrfout_dir_for_params(params)
        os.makedirs(local_out_dir, exist_ok=True)
        _append_log(task, f"[系统] 保存到: {local_out_dir}")

        download_cmd = f"ls {wrf_work_dir}/wrfout_d02_*"
        result = hpc.execute(download_cmd, timeout=30)
        remote_files = [f.strip() for f in result["stdout"].strip().split("\n") if f.strip()]
        total = len(remote_files)
        _append_log(task, f"[系统] 共 {total} 个 wrfout 文件，开始下载到本地...")
        _update_step(task, 5, "download", log=f"共 {total} 个文件，开始下载...")
        for i, rf in enumerate(remote_files):
            local_path = local_out_dir / Path(rf).name
            fname = Path(rf).name
            _append_log(task, f"[下载] ({i+1}/{total}) {fname}")
            _update_step(task, 5, "download", log=f"下载: {fname} ({i+1}/{total})")
            res = hpc.get_file(rf, str(local_path))
            if res["returncode"] != 0:
                _append_log(task, f"[错误] 下载失败: {fname}")
                _update_step(task, 5, "download", log=f"下载失败: {fname} - {res['stderr'][-100:]}")
        _append_log(task, "[成功] 所有文件下载完成")

    finally:
        hpc.close()

    # 生成可视化（从对应 wrfout 子目录读取）
    _update_step(task, 6, "viz")
    viz_name = wrfout_tag(params)
    start_dt, end_dt = params_to_dt_range(params)
    run_viz_export(viz_name, start_dt=start_dt, end_dt=end_dt,
                   wrfout_dir=wrfout_dir_for_params(params),
                   ref_lat=params['ref_lat'], ref_lon=params['ref_lon'])
    # 删除 wrfout 结果文件（已生成 viz，不再需要原始数据）
    _delete_wrfout(wrfout_dir_for_params(params))
    task["viz_url"] = f"/visualize/{viz_name}"
    _finish_task(task)


def make_log_callback(task):
    """为任务创建日志回调函数，SSH/scp 输出通过它推送到 SSE"""
    def callback(line):
        _append_log(task, line)
    return callback


def find_color_schemes():
    """获取颜色方案配置（供模板使用）"""
    from wrfbaidumap import WRFVisualizer
    v = WRFVisualizer()
    return v.color_schemes


def _update_step(task, step, step_name, log=""):
    """更新任务步骤状态"""
    with tasks_lock:
        task["current_step"] = step
        task["status"] = "running"
        if log:
            task["log"] = log


def _append_log(task, line):
    """追加日志行到任务状态，带时间戳"""
    from datetime import datetime
    ts = datetime.now().strftime("%H:%M:%S")
    with tasks_lock:
        logs = task.get("logs", [])
        logs.append({"time": ts, "text": line})
        if len(logs) > 500:  # 防止日志过多
            logs[:] = logs[-500:]
        task["logs"] = logs
        task["log"] = line  # 最新一行保持同步


def _finish_task(task):
    """标记任务完成"""
    with tasks_lock:
        task["status"] = "done"
        task["current_step"] = 7


def _delete_wrfout(wrfout_dir):
    """删除 wrfout 目录（viz 已生成，不再需要原始数据）"""
    import shutil
    try:
        if wrfout_dir and wrfout_dir.exists():
            shutil.rmtree(str(wrfout_dir))
    except Exception:
        pass


# === Flask 路由 ===

@app.route("/")
def index():
    api_key = os.environ.get("BAIDU_MAP_AK", "68jOM2M5FcMvsrgiGnZsh7kG3u6Uv2yv")
    return render_template_string(INDEX_HTML, api_key=api_key)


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
            data[k] = int(data[k])

    # 校验物理参数兼容性
    is_valid, warnings = validate_physics(data)
    if warnings:
        # 记录警告但不阻止提交（前端已校验）
        import logging
        logging.warning(f"物理参数兼容性警告: {'; '.join(warnings)}")

    # 数据源参数
    data_source = data.get("data_source", "era5")
    if data_source not in ("era5", "gfs"):
        data_source = "era5"
    data["data_source"] = data_source
    # 自动设置 num_metgrid_levels
    if "num_metgrid_levels" not in data:
        data["num_metgrid_levels"] = 34 if data_source == "gfs" else 38

    task_id = uuid.uuid4().hex[:12]

    # 判断是否需要超算
    # 优先级：默认快速路径 > 精确匹配本地 viz > 精确匹配本地 wrfout > 时间包含匹配 viz/wrfout > 超算
    is_default = params_equal(data, DEFAULT_PARAMS)
    covered, _ = local_wrfout_covers(data)
    viz_exists = find_viz_for_params(data)
    cov_source, cov_name = find_local_coverage(data)
    needs_hpc = not (is_default and find_existing_viz()) and not covered and not viz_exists and not cov_source
    needs_password = needs_hpc

    with tasks_lock:
        tasks[task_id] = {
            "status": "pending",
            "params": data,
            "current_step": 0,
            "needs_password": needs_password,
            "log": "",
            "viz_url": "",
            "error": None,
        }

    run_task(task_id, data)
    return jsonify({"task_id": task_id, "needs_password": needs_password})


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
                "current_step": step,
                "log": log,
                "logs": logs,
            }

            if status == "done":
                data["viz_url"] = task.get("viz_url", "")
                yield f"data: {json.dumps(data)}\n\n"
                break
            elif status == "error":
                data["error"] = task.get("error", "未知错误")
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
    api_key = os.environ.get("BAIDU_MAP_AK", "68jOM2M5FcMvsrgiGnZsh7kG3u6Uv2yv")
    color_schemes = find_color_schemes()
    return render_template(
        "visualization.html",
        viz_id=viz_id,
        api_key=api_key,
        color_schemes=color_schemes
    )


@app.route("/api/viz-data/<viz_id>/<data_type>")
def viz_data(viz_id, data_type):
    """提供可视化数据 JSON 文件"""
    allowed = {"polygons", "variables", "meta"}
    if data_type not in allowed:
        return jsonify({"error": "不支持的数据类型"}), 400
    file_path = OUTPUT_DIR / "viz" / viz_id / f"{data_type}.json"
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

    if not wrfout_dir.exists() or not any(wrfout_dir.glob("wrfout_d02_*")):
        return jsonify({"error": "本地不存在 wrfout 结果文件"}), 404

    try:
        start_dt = datetime(int(start[:4]), int(start[4:6]), int(start[6:8]), 0)
        end_dt = datetime(int(end[:4]), int(end[4:6]), int(end[6:8]), 0)
        run_viz_export(viz_name, start_dt=start_dt, end_dt=end_dt, wrfout_dir=str(wrfout_dir),
                       ref_lat=lat, ref_lon=lon)
        _delete_wrfout(wrfout_dir)
        return jsonify({"status": "ok", "view_url": f"/visualize/{viz_name}"})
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

    # 启动后自动扫描本地 wrfout 文件，生成可视化并删除原始数据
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
                    # 删除原始 wrfout 文件
                    for f in root_wrfout:
                        f.unlink()
                    print(f"  [后台] ✓ 默认数据处理完成")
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
                    _delete_wrfout(d)
                    continue

                print(f"  [后台] 生成 {viz_name} 的可视化...")
                try:
                    run_viz_export(viz_name, start_dt=s_dt, end_dt=e_dt,
                                   wrfout_dir=str(d), ref_lat=lat, ref_lon=lon)
                    _delete_wrfout(d)
                    print(f"  [后台] ✓ {viz_name} 可视化已生成")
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
