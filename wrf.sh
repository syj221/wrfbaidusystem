#!/bin/bash
#===============================================================================
# WRF 自动化处理脚本
# 功能：数据准备、环境搭建、WPS处理、WRF运行
# 用户：xiajingming / shaoyongjin
# 日期：2026-04-28
#===============================================================================

# 设置严格模式
set -e  # 遇到错误立即退出
set -u  # 使用未定义变量时退出

# 颜色定义（用于输出显示）
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color

#===============================================================================
# 基础路径配置
#===============================================================================
WRF_RUNTIME="${WRF_RUNTIME:-hpc}"
if [ "$WRF_RUNTIME" = "macos" ]; then
    export USER_HOME="${USER_HOME:-$HOME}"
    export WORK_DIR="${WORK_DIR:-${USER_HOME}/wrf-macos/work}"
    export ERA5_DATA_DIR="${ERA5_DATA_DIR:-${USER_HOME}/Data/ERA5}"
    export ERA5_SOURCE_DIR="${ERA5_SOURCE_DIR:-}"
    export GEOG_DATA_PATH="${GEOG_DATA_PATH:-${USER_HOME}/wrf-macos/WPS_GEOG}"
    export WPS_INSTALL_DIR="${WPS_INSTALL_DIR:-${USER_HOME}/wrf-macos/install/WPS-4.7.0}"
    export WPS_RUNTIME_DIR="${WPS_RUNTIME_DIR:-${USER_HOME}/wrf-macos/src/WPS-4.7.0}"
    export WRF_INSTALL_DIR="${WRF_INSTALL_DIR:-${USER_HOME}/wrf-macos/install/WRF-4.8.0}"
    export WRF_ENV_DIR="${WRF_ENV_DIR:-${USER_HOME}/wrf-macos/env}"
else
    export USER_HOME="/share/home/xiajingming/xjm_shaoyongjin"

# 数据与模型目录
export ERA5_DATA_DIR="${USER_HOME}/Data/ERA5"           # ERA5数据目录
export MODEL_DIR="${USER_HOME}/Model"                   # 模型源码目录
export WORK_DIR="${USER_HOME}/WRFwork"                  # 工作目录

# 系统级共享数据目录（只读）
export ERA5_SOURCE_DIR="/share/data/ERA5"              # 系统ERA5源数据
export GEOG_DATA_PATH="/share/data/WPS_GEOG"           # 地理静态数据

# 模型源文件夹名称
WPS_SOURCE_DIR="${MODEL_DIR}/WPSV4.2"
WRF_SOURCE_DIR="${MODEL_DIR}/WRFV4.5.2"
fi

#===============================================================================
# 时间配置 - 交互式输入（支持通过环境变量 WRF_NONINTERACTIVE=true 跳过交互）
#===============================================================================
if [ "${WRF_NONINTERACTIVE:-}" = "true" ]; then
    START_YEAR=${WRF_START_YEAR:-2025}
    START_MONTH=${WRF_START_MONTH:-04}
    START_DAY=${WRF_START_DAY:-01}
    START_HOUR=${WRF_START_HOUR:-00}
    END_YEAR=${WRF_END_YEAR:-2025}
    END_MONTH=${WRF_END_MONTH:-04}
    END_DAY=${WRF_END_DAY:-04}
    END_HOUR=${WRF_END_HOUR:-00}
    REF_LAT=${WRF_REF_LAT:-32.048}
    REF_LON=${WRF_REF_LON:-118.825}
else
    DEF_START_YEAR=2025
    DEF_START_MONTH=04
    DEF_START_DAY=01
    DEF_START_HOUR=00
    DEF_END_YEAR=2025
    DEF_END_MONTH=04
    DEF_END_DAY=04
    DEF_END_HOUR=00

    read -p "请输入模拟开始日期 (YYYY-MM-DD HH) [默认: ${DEF_START_YEAR}-${DEF_START_MONTH}-${DEF_START_DAY} ${DEF_START_HOUR}:00]: " start_input
    if [ -n "$start_input" ]; then
        START_YEAR=$(echo "$start_input" | awk '{print $1}' | cut -d'-' -f1)
        START_MONTH=$(echo "$start_input" | awk '{print $1}' | cut -d'-' -f2)
        START_DAY=$(echo "$start_input" | awk '{print $1}' | cut -d'-' -f3)
        START_HOUR=$(echo "$start_input" | awk '{print $2}' | cut -d':' -f1)
        [ -z "$START_HOUR" ] && START_HOUR=00
    else
        START_YEAR=$DEF_START_YEAR
        START_MONTH=$DEF_START_MONTH
        START_DAY=$DEF_START_DAY
        START_HOUR=$DEF_START_HOUR
    fi

    read -p "请输入模拟结束日期 (YYYY-MM-DD HH) [默认: ${DEF_END_YEAR}-${DEF_END_MONTH}-${DEF_END_DAY} ${DEF_END_HOUR}:00]: " end_input
    if [ -n "$end_input" ]; then
        END_YEAR=$(echo "$end_input" | awk '{print $1}' | cut -d'-' -f1)
        END_MONTH=$(echo "$end_input" | awk '{print $1}' | cut -d'-' -f2)
        END_DAY=$(echo "$end_input" | awk '{print $1}' | cut -d'-' -f3)
        END_HOUR=$(echo "$end_input" | awk '{print $2}' | cut -d':' -f1)
        [ -z "$END_HOUR" ] && END_HOUR=00
    else
        END_YEAR=$DEF_END_YEAR
        END_MONTH=$DEF_END_MONTH
        END_DAY=$DEF_END_DAY
        END_HOUR=$DEF_END_HOUR
    fi
    REF_LAT=32.048
    REF_LON=118.825
fi

# 格式化补齐两位数
fmt2() { printf "%02d" "$((10#$1))"; }
fmt4() { printf "%04d" "$((10#$1))"; }

START_YEAR=$(fmt4 "$START_YEAR")
START_MONTH=$(fmt2 "$START_MONTH")
START_DAY=$(fmt2 "$START_DAY")
START_HOUR=$(fmt2 "$START_HOUR")
END_YEAR=$(fmt4 "$END_YEAR")
END_MONTH=$(fmt2 "$END_MONTH")
END_DAY=$(fmt2 "$END_DAY")
END_HOUR=$(fmt2 "$END_HOUR")

# 生成带时间特征的工作目录后缀，用于区分不同任务
TASK_TAG="${WRF_TASK_TAG:-${START_YEAR}${START_MONTH}${START_DAY}_${END_YEAR}${END_MONTH}${END_DAY}_lat${REF_LAT}_lon${REF_LON}}"

#===============================================================================
# 函数定义
#===============================================================================

# 打印带颜色的信息
log_info() {
    echo -e "${GREEN}[✓ INFO]${NC}  $(date '+%Y-%m-%d %H:%M:%S') - $1"
}

log_warn() {
    echo -e "${YELLOW}[⚠ WARN]${NC}  $(date '+%Y-%m-%d %H:%M:%S') - $1"
}

log_error() {
    echo -e "${RED}[✗ ERROR]${NC} $(date '+%Y-%m-%d %H:%M:%S') - $1"
}

log_step() {
    echo -e "\n${CYAN}╔════════════════════════════════════════════════════════════════╗${NC}"
    echo -e "${CYAN}║  $1${NC}"
    echo -e "${CYAN}╚════════════════════════════════════════════════════════════════╝${NC}"
}

# 错误检查函数
check_status() {
    if [ $? -ne 0 ]; then
        log_error "$1"
        return 1
    else
        log_info "$1 - 成功"
        return 0
    fi
}

load_runtime_environment() {
    if [ "$WRF_RUNTIME" = "macos" ]; then
        if [ ! -x "${WRF_ENV_DIR}/bin/mpirun" ]; then
            log_error "未找到 macOS WRF 运行环境: ${WRF_ENV_DIR}"
            exit 1
        fi
        export PATH="${WRF_ENV_DIR}/bin:${PATH}"
        export DYLD_FALLBACK_LIBRARY_PATH="${WRF_ENV_DIR}/lib:${DYLD_FALLBACK_LIBRARY_PATH:-}"
        # WRF 随附的 RRTMG 查找表是大端序 Fortran 非格式化记录；
        # Apple Silicon 上的 gfortran 默认小端读取会在辐射初始化时误报 EOF。
        export GFORTRAN_CONVERT_UNIT="${GFORTRAN_CONVERT_UNIT:-big_endian}"
        export SDKROOT="${SDKROOT:-$(xcrun --show-sdk-path)}"
        return
    fi
    if command -v module &> /dev/null; then
        module purge
        module load intel hdf5 netcdf jasper libpng zlib openmpi/4.1.4
    else
        log_warn "module命令不可用，请手动加载环境变量"
    fi
}

# 跨平台日期转 epoch 秒 (兼容 Linux date -d 和 macOS date -j)
# 用法: date_to_epoch "YYYY-MM-DD HH:MM:SS"
date_to_epoch() {
    local dt="$1"
    if date -d "$dt" +%s 2>/dev/null; then
        return 0
    fi
    # macOS fallback: date -j -f "%Y-%m-%d %H:%M:%S" "2025-04-01 00:00:00" +%s
    if date -j -f "%Y-%m-%d %H:%M:%S" "$dt" +%s 2>/dev/null; then
        return 0
    fi
    echo "0"
    return 1
}

domain_value() {
    local prefix="$1"
    local lvl="$2"
    local fallback="$3"
    local suffix
    suffix=$(fmt2 "$lvl")
    local var="${prefix}_D${suffix}"
    echo "${!var:-$fallback}"
}

csv_join_domains() {
    local prefix="$1"
    local fallback="$2"
    local out=""
    local max_dom=${WRF_MAX_DOM:-2}
    for lvl in $(seq 1 "$max_dom"); do
        local value
        value=$(domain_value "$prefix" "$lvl" "$fallback")
        if [ -z "$out" ]; then out="$value"; else out="${out}, ${value}"; fi
    done
    echo "$out"
}

csv_repeat() {
    local value="$1"
    local out=""
    local max_dom=${WRF_MAX_DOM:-2}
    for lvl in $(seq 1 "$max_dom"); do
        if [ -z "$out" ]; then out="$value"; else out="${out}, ${value}"; fi
    done
    echo "$out"
}

csv_parent_ids_wps() {
    local out=""
    local max_dom=${WRF_MAX_DOM:-2}
    for lvl in $(seq 1 "$max_dom"); do
        local value=1
        if [ "$lvl" -gt 2 ]; then value=$((lvl - 1)); fi
        if [ -z "$out" ]; then out="$value"; else out="${out}, ${value}"; fi
    done
    echo "$out"
}

csv_parent_ids_wrf() {
    local out=""
    local max_dom=${WRF_MAX_DOM:-2}
    for lvl in $(seq 1 "$max_dom"); do
        local value=0
        if [ "$lvl" -gt 1 ]; then value=$((lvl - 1)); fi
        if [ -z "$out" ]; then out="$value"; else out="${out}, ${value}"; fi
    done
    echo "$out"
}

csv_grid_ids() {
    local out=""
    local max_dom=${WRF_MAX_DOM:-2}
    for lvl in $(seq 1 "$max_dom"); do
        if [ -z "$out" ]; then out="$lvl"; else out="${out}, ${lvl}"; fi
    done
    echo "$out"
}

csv_grid_ratios() {
    local out="1"
    local max_dom=${WRF_MAX_DOM:-2}
    for lvl in $(seq 2 "$max_dom"); do
        local parent_dx child_dx ratio
        parent_dx=$(domain_value "WRF_DX" $((lvl - 1)) 27000)
        child_dx=$(domain_value "WRF_DX" "$lvl" 9000)
        ratio=$(( parent_dx / child_dx ))
        out="${out}, ${ratio}"
    done
    echo "$out"
}

csv_parent_starts() {
    local axis="$1"
    local out="1"
    local max_dom=${WRF_MAX_DOM:-2}
    for lvl in $(seq 2 "$max_dom"); do
        local var value
        if [ "$axis" = "i" ]; then
            var="WRF_I_PARENT_START_D$(printf "%02d" "$lvl")"
            value=${!var:-${WRF_I_PARENT_START:-6}}
        else
            var="WRF_J_PARENT_START_D$(printf "%02d" "$lvl")"
            value=${!var:-${WRF_J_PARENT_START:-6}}
        fi
        out="${out}, ${value}"
    done
    echo "$out"
}

csv_nested_flags() {
    local first="$1"
    local rest="$2"
    local out="$first"
    local max_dom=${WRF_MAX_DOM:-2}
    for lvl in $(seq 2 "$max_dom"); do
        out="${out}, ${rest}"
    done
    echo "$out"
}

select_safe_mpi_processes() {
    local requested="$1"
    local max_dom="${WRF_MAX_DOM:-1}"
    local min_e_we=999999 min_e_sn=999999
    local lvl e_we e_sn
    for lvl in $(seq 1 "$max_dom"); do
        e_we=$(domain_value "WRF_E_WE" "$lvl" 100)
        e_sn=$(domain_value "WRF_E_SN" "$lvl" 80)
        [ "$e_we" -lt "$min_e_we" ] && min_e_we="$e_we"
        [ "$e_sn" -lt "$min_e_sn" ] && min_e_sn="$e_sn"
    done

    if [ "$requested" -le 1 ]; then
        echo 1
        return
    fi

    # WRF 的二维域分解在每个方向至少需要 10 个格点。使用请求进程数的
    # 平方根作为保守分解尺度；不满足时退回单进程，避免 MPI_ABORT。
    local side=1
    while [ $((side * side)) -lt "$requested" ]; do side=$((side + 1)); done
    local required=$((10 * side))
    if [ "$min_e_we" -lt "$required" ] || [ "$min_e_sn" -lt "$required" ]; then
        log_warn "最小嵌套域为 ${min_e_we}×${min_e_sn}，不足以安全使用 ${requested} 个MPI进程（至少需 ${required}×${required}）；自动降为 1" >&2
        echo 1
        return
    fi
    echo "$requested"
}

load_task_config() {
    if [ -z "${WRF_TASK_CONFIG:-}" ] || [ ! -f "${WRF_TASK_CONFIG}" ]; then
        return 0
    fi
    log_info "读取任务配置: ${WRF_TASK_CONFIG}"
    local pybin=""
    if command -v python3 >/dev/null 2>&1; then
        pybin=python3
    elif command -v python >/dev/null 2>&1; then
        pybin=python
    else
        log_warn "未找到 python/python3，跳过 task_config.json，使用环境变量"
        return 0
    fi
    local exports
    exports=$("$pybin" - "$WRF_TASK_CONFIG" <<'PY'
import json, shlex, sys
path = sys.argv[1]
with open(path, encoding="utf-8") as fh:
    cfg = json.load(fh)

def emit(name, value):
    if value is None:
        return
    print(f"export {name}={shlex.quote(str(value))}")

tr = cfg.get("time_range", {})
center = cfg.get("center", {})
phys = cfg.get("physics", {})
emit("WRF_TASK_TAG", cfg.get("output", {}).get("task_tag") or cfg.get("display_id"))
emit("WRF_DATA_SOURCE", cfg.get("data_source", "era5"))
emit("WRF_MAX_DOM", cfg.get("max_dom", len(cfg.get("domains", [])) or 1))
emit("WRF_START_YEAR", tr.get("start_year"))
emit("WRF_START_MONTH", f"{int(tr.get('start_month')):02d}" if tr.get("start_month") is not None else None)
emit("WRF_START_DAY", f"{int(tr.get('start_day')):02d}" if tr.get("start_day") is not None else None)
emit("WRF_START_HOUR", f"{int(tr.get('start_hour')):02d}" if tr.get("start_hour") is not None else None)
emit("WRF_END_YEAR", tr.get("end_year"))
emit("WRF_END_MONTH", f"{int(tr.get('end_month')):02d}" if tr.get("end_month") is not None else None)
emit("WRF_END_DAY", f"{int(tr.get('end_day')):02d}" if tr.get("end_day") is not None else None)
emit("WRF_END_HOUR", f"{int(tr.get('end_hour')):02d}" if tr.get("end_hour") is not None else None)
emit("WRF_REF_LAT", center.get("lat"))
emit("WRF_REF_LON", center.get("lon"))
mapping = {
    "num_metgrid_levels": "WRF_NUM_METGRID_LEVELS",
    "mp_physics": "WRF_MP_PHYSICS",
    "cu_physics": "WRF_CU_PHYSICS",
    "ra_lw_physics": "WRF_RA_LW_PHYSICS",
    "ra_sw_physics": "WRF_RA_SW_PHYSICS",
    "bl_pbl_physics": "WRF_BL_PBL_PHYSICS",
    "sf_sfclay_physics": "WRF_SF_SFCLAY_PHYSICS",
    "sf_surface_physics": "WRF_SF_SURFACE_PHYSICS",
    "sf_urban_physics": "WRF_SF_URBAN_PHYSICS",
    "num_soil_layers": "WRF_NUM_SOIL_LAYERS",
    "num_land_cat": "WRF_NUM_LAND_CAT",
    "radt": "WRF_RADT",
}
for key, env in mapping.items():
    emit(env, phys.get(key))
if cfg.get("data_source", "era5") == "gfs":
    # 标准 GFS Vtable 的 met_em 垂直维度为 34；即使旧任务配置残留了
    # ERA5 的 38，也必须在运行前纠正，否则 real.exe 会拒绝初始化。
    emit("WRF_NUM_METGRID_LEVELS", 34)
gfs = cfg.get("gfs_cache", {})
emit("WRF_GFS_DATE", gfs.get("gfs_cycle_date") or gfs.get("cycle_date"))
emit("WRF_GFS_HOUR", gfs.get("gfs_cycle_hour") or gfs.get("cycle_hour"))
if gfs.get("gfs_forecast_hours") or gfs.get("forecast_hours"):
    hours = gfs.get("gfs_forecast_hours") or gfs.get("forecast_hours")
    emit("WRF_GFS_FORECAST_HOURS", " ".join(f"{int(h):03d}" for h in hours))
emit("WRF_GFS_CACHE_MODE", gfs.get("mode"))
emit("WRF_GFS_FILE_INTERVAL_HOURS", gfs.get("gfs_file_interval_hours"))
assim = cfg.get("assimilation", {})
emit("WRF_ASSIMILATION_SCHEME", assim.get("scheme"))
for key, value in (assim.get("params") or {}).items():
    emit(f"WRF_ASSIM_{key.upper()}", value)
for idx, domain in enumerate(cfg.get("domains", []), 1):
    suffix = f"D{idx:02d}"
    emit(f"WRF_DX_{suffix}", domain.get("dx"))
    emit(f"WRF_DY_{suffix}", domain.get("dy"))
    emit(f"WRF_E_WE_{suffix}", domain.get("e_we"))
    emit(f"WRF_E_SN_{suffix}", domain.get("e_sn"))
    emit(f"WRF_I_PARENT_START_{suffix}", domain.get("i_parent_start"))
    emit(f"WRF_J_PARENT_START_{suffix}", domain.get("j_parent_start"))
PY
)
    eval "$exports"
    START_YEAR=${WRF_START_YEAR:-$START_YEAR}
    START_MONTH=${WRF_START_MONTH:-$START_MONTH}
    START_DAY=${WRF_START_DAY:-$START_DAY}
    START_HOUR=${WRF_START_HOUR:-$START_HOUR}
    END_YEAR=${WRF_END_YEAR:-$END_YEAR}
    END_MONTH=${WRF_END_MONTH:-$END_MONTH}
    END_DAY=${WRF_END_DAY:-$END_DAY}
    END_HOUR=${WRF_END_HOUR:-$END_HOUR}
    REF_LAT=${WRF_REF_LAT:-$REF_LAT}
    REF_LON=${WRF_REF_LON:-$REF_LON}
    TASK_TAG=${WRF_TASK_TAG:-$TASK_TAG}
}

stage_status_file() {
    echo "${STAGE_STATUS_FILE:-${WORK_DIR}/stage_status_${TASK_TAG}.jsonl}"
}

write_stage() {
    local stage="$1"
    local status="$2"
    local message="${3:-}"
    local file
    local record
    file=$(stage_status_file)
    mkdir -p "$(dirname "$file")" 2>/dev/null || true
    record=$(printf '{"time":"%s","stage":"%s","status":"%s","message":"%s"}' \
        "$(date '+%Y-%m-%d %H:%M:%S')" "$stage" "$status" "$(echo "$message" | sed 's/"/\\"/g')")
    printf '%s\n' "$record" >> "$file"
    # 本机任务没有远端轮询器；同时输出机器可读记录，供 Web 服务实时更新
    # 与超算一致的页面阶段。远端仍以 stage_status 文件为权威来源。
    printf '[stage-status] %s\n' "$record"
}

#===============================================================================
# 步骤1: 数据准备
# 在 ${ERA5_DATA_DIR}/ 下按年月建目录，链接 /share/data/ERA5/ 源文件
#===============================================================================
step1_data_preparation() {
    log_step "步骤1: 数据准备 - 按模拟时段检查用户数据/从系统源目录链接ERA5数据"
    log_info "用户数据目录: ${ERA5_DATA_DIR}"
    log_info "系统源数据目录: ${ERA5_SOURCE_DIR}"

    # 收集模拟时段覆盖的所有年月
    local year_months=()
    local cur_year=$START_YEAR
    while [ "$cur_year" -le "$END_YEAR" ]; do
        local first_month last_month
        if [ "$cur_year" -eq "$START_YEAR" ] && [ "$cur_year" -eq "$END_YEAR" ]; then
            first_month=$((10#$START_MONTH))
            last_month=$((10#$END_MONTH))
        elif [ "$cur_year" -eq "$START_YEAR" ]; then
            first_month=$((10#$START_MONTH))
            last_month=12
        elif [ "$cur_year" -eq "$END_YEAR" ]; then
            first_month=1
            last_month=$((10#$END_MONTH))
        else
            first_month=1
            last_month=12
        fi

        local cur_month=$first_month
        while [ "$cur_month" -le "$last_month" ]; do
            local ym=$(printf "%04d%02d" $cur_year $cur_month)
            year_months+=("$ym")
            cur_month=$((cur_month + 1))
        done
        cur_year=$((cur_year + 1))
    done

    log_info "需要覆盖的年月: ${year_months[*]}"

    local total_links=0
    local already_have=0

    for ym in "${year_months[@]}"; do
        local ym_year=${ym:0:4}
        local ym_month=${ym:4:2}
        local user_dir="${ERA5_DATA_DIR}/${ym_year}/${ym_month}"

        # 1. 先检查用户目录下是否已有对应时段的文件
        if [ -d "$user_dir" ] && [ "$(ls -A "$user_dir" 2>/dev/null)" ]; then
            local file_count=$(ls -1 "$user_dir" | wc -l)
            log_info "  ${ym_year}/${ym_month}: 用户目录已有 ${file_count} 个文件，跳过"
            already_have=$((already_have + file_count))
            continue
        fi

        # 2. 用户目录为空，去系统源目录的对应年子目录下查找
        local source_year_dir="${ERA5_SOURCE_DIR}/${ym_year}"
        if [ ! -d "$source_year_dir" ]; then
            log_error "系统源目录缺少 ${ym_year} 年子目录: ${source_year_dir}"
            exit 1
        fi

        log_info "  ${ym_year}/${ym_month}: 用户目录为空，从系统源目录 ${source_year_dir} 查找并链接..."
        mkdir -p "$user_dir"

        # 在该年目录下查找包含对应年月模式的文件
        local found=0
        for src_file in "${source_year_dir}"/*; do
            [ -f "$src_file" ] || continue
            local filename=$(basename "$src_file")

            # 从文件名提取年月，确认匹配目标年月
            local file_year=""
            local file_month=""
            if [[ "$filename" =~ ([0-9]{4})(0[1-9]|1[0-2]) ]]; then
                file_year="${BASH_REMATCH[1]}"
                file_month="${BASH_REMATCH[2]}"
            elif [[ "$filename" =~ ([0-9]{4})-(0[1-9]|1[0-2]) ]]; then
                file_year="${BASH_REMATCH[1]}"
                file_month="${BASH_REMATCH[2]}"
            fi

            if [ "$file_year" = "$ym_year" ] && [ "$file_month" = "$ym_month" ]; then
                ln -sf "$src_file" "${user_dir}/${filename}"
                total_links=$((total_links + 1))
                found=$((found + 1))
                log_info "    链接: ${filename}"
            fi
        done

        if [ "$found" -eq 0 ]; then
            log_error "系统源目录 ${source_year_dir} 下没有找到 ${ym_year}${ym_month} 时段的数据文件"
            exit 1
        fi
    done

    log_info "用户目录已有文件: ${already_have} 个"
    log_info "本次新创建链接: ${total_links} 个"

    # 显示用户数据目录结构
    if [ -d "${ERA5_DATA_DIR}" ]; then
        log_info "用户数据目录内容:"
        find ${ERA5_DATA_DIR} -type f -o -type l | sort | head -30
    fi

    log_info "数据准备完成！"
}

#===============================================================================
# 步骤1b: GFS 数据准备 (当 WRF_DATA_SOURCE=gfs 时替代 step1)
# 检查本机缓存的 GFS 0.25° 全球分析/预报数据，并按 cycle/fhour 复用
#===============================================================================
step1_gfs_data_preparation() {
    log_step "步骤1 (GFS): 检查本机缓存的 GFS 分析/预报数据"

    local gfs_root="${WRF_GFS_CACHE_ROOT:-${USER_HOME}/Data/GFS}"
    local gfs_date="${WRF_GFS_DATE:-}"
    local gfs_hour="${WRF_GFS_HOUR:-}"
    local forecast_hours="${WRF_GFS_FORECAST_HOURS:-}"
    if [ -z "$gfs_date" ] || [ -z "$gfs_hour" ] || [ -z "$forecast_hours" ]; then
        log_error "缺少 Web 端选择的 GFS cycle/forecast hour 信息"
        write_stage "failed" "error" "GFS forecast hour 未导出"
        exit 1
    fi
    gfs_hour=$(fmt2 "$gfs_hour")

    log_info "GFS Cycle: ${gfs_date}/${gfs_hour}Z"
    local gfs_dir="${gfs_root}/${gfs_date}${gfs_hour}"

    log_info "GFS缓存目录: ${gfs_dir}"
    if [ "${WRF_RUNTIME:-hpc}" = "macos" ]; then
        log_info "GFS 数据由 Web 服务下载并保存在本机缓存；本机运行不会上传任何 GFS 文件"
    else
        log_info "GFS 数据由 Web 服务准备到超算缓存；超算端不会联网下载"
    fi
    log_info "需要的 forecast hours: ${forecast_hours}"
    log_info "GFS缓存模式: ${WRF_GFS_CACHE_MODE:-global_cycle_fhour}"

    if [ ! -d "$gfs_dir" ]; then
        log_error "GFS缓存目录不存在: ${gfs_dir}"
        log_error "请先由 Web 服务下载并校验完整 GFS 文件到该缓存目录"
        write_stage "failed" "error" "GFS缓存目录不存在: ${gfs_dir}"
        exit 1
    fi

    local manifest="${gfs_dir}/manifest.json"
    if [ -f "$manifest" ]; then
        log_info "发现 manifest.json，将校验文件大小和 SHA256"
    else
        log_warn "未发现 manifest.json，仅校验文件存在且非空"
    fi
    local manifest_py=""
    if command -v python3 >/dev/null 2>&1; then
        manifest_py=python3
    elif command -v python >/dev/null 2>&1; then
        manifest_py=python
    fi

    # 检查 GFS 数据 (完整全球文件，按 cycle/fhour 复用)
    local ready=0
    local missing=0
    for fh in ${forecast_hours}; do
        fh=$(printf "%03d" "$((10#$fh))")
        local outfile="${gfs_dir}/gfs.t${gfs_hour}z.pgrb2.0p25.f${fh}"
        if [ -f "$outfile" ] && [ -s "$outfile" ]; then
            local fsize
            # macOS 的 wc 输出带前导空格；须去除空白后再与 JSON 数字比较。
            fsize=$(wc -c < "$outfile" 2>/dev/null | tr -d '[:space:]')
            fsize=${fsize:-?}
            if [ -f "$manifest" ]; then
                if [ -z "$manifest_py" ]; then
                    log_error "  无法校验 manifest: 未找到 python/python3"
                    missing=$((missing + 1))
                    continue
                fi
                local expected_size expected_sha actual_sha
                expected_size=$("$manifest_py" - "$manifest" "$(basename "$outfile")" <<'PY'
import json, sys
manifest, name = sys.argv[1], sys.argv[2]
with open(manifest, encoding="utf-8") as fh:
    data = json.load(fh)
for item in data.get("files", []):
    if item.get("name") == name:
        print(item.get("size", ""))
        break
PY
)
                expected_sha=$("$manifest_py" - "$manifest" "$(basename "$outfile")" <<'PY'
import json, sys
manifest, name = sys.argv[1], sys.argv[2]
with open(manifest, encoding="utf-8") as fh:
    data = json.load(fh)
for item in data.get("files", []):
    if item.get("name") == name:
        print(item.get("sha256", ""))
        break
PY
)
                if [ -z "$expected_size" ] || [ -z "$expected_sha" ]; then
                    log_error "  manifest 缺少文件记录: $(basename "$outfile")"
                    missing=$((missing + 1))
                    continue
                fi
                if [ "$fsize" != "$expected_size" ]; then
                    log_error "  文件大小不一致: f${fh} (${fsize}/${expected_size} bytes)"
                    missing=$((missing + 1))
                    continue
                fi
                if command -v sha256sum >/dev/null 2>&1; then
                    actual_sha=$(sha256sum "$outfile" | awk '{print $1}')
                else
                    actual_sha=$(shasum -a 256 "$outfile" | awk '{print $1}')
                fi
                if [ "$actual_sha" != "$expected_sha" ]; then
                    log_error "  SHA256 不一致: f${fh} (${actual_sha} != ${expected_sha})"
                    missing=$((missing + 1))
                    continue
                fi
            fi
            log_info "  缓存校验通过: f${fh} (${fsize} bytes)"
            ready=$((ready + 1))
            continue
        fi
        log_error "  缺少 forecast hour: f${fh} (${outfile})"
        missing=$((missing + 1))
    done

    if [ "$missing" -gt 0 ]; then
        log_error "GFS 数据不完整: 缺少 ${missing} 个必需 forecast hour"
        write_stage "failed" "error" "GFS 数据不完整: 缺少 ${missing} 个必需 forecast hour"
        exit 1
    fi

    log_info "GFS 数据准备完成: 共 ${ready} 个文件 → ${gfs_dir}/"
}

#===============================================================================
# 步骤2: 环境搭建
# 创建带时间特征命名的 WRF/WPS 工作目录
#===============================================================================
step2_environment_setup() {
    log_step "步骤2: 环境搭建 - 加载环境、创建工作目录、复制模型源码"

    # 1. 加载运行环境
    log_info "加载编译和运行环境..."
    load_runtime_environment

    # 2. 创建带时间特征命名的工作目录
    local wps_work_dir="${WORK_DIR}/WPS_${TASK_TAG}"
    local wrf_work_dir="${WORK_DIR}/WRF_${TASK_TAG}"
    local logs_dir="${WORK_DIR}/logs_${TASK_TAG}"

    export WPS_WORK_DIR="$wps_work_dir"
    export WRF_WORK_DIR="$wrf_work_dir"
    export LOGS_DIR="$logs_dir"

    log_info "WPS工作目录: ${WPS_WORK_DIR}"
    log_info "WRF工作目录: ${WRF_WORK_DIR}"
    log_info "日志目录: ${LOGS_DIR}"

    mkdir -p ${WPS_WORK_DIR}
    mkdir -p ${WRF_WORK_DIR}/run
    mkdir -p ${LOGS_DIR}
    check_status "创建工作目录" || exit 1

    # 3. 准备 WPS 运行表
    log_info "准备WPS模型文件..."
    if [ "$WRF_RUNTIME" = "macos" ]; then
        if [ ! -d "${WPS_RUNTIME_DIR}" ] || [ ! -x "${WPS_INSTALL_DIR}/bin/geogrid" ]; then
            log_error "macOS WPS 安装不完整: ${WPS_RUNTIME_DIR} / ${WPS_INSTALL_DIR}"
            exit 1
        fi
        cp -R "${WPS_RUNTIME_DIR}/geogrid" "${WPS_RUNTIME_DIR}/ungrib" \
              "${WPS_RUNTIME_DIR}/metgrid" "${WPS_WORK_DIR}/"
        ln -sf "${WPS_INSTALL_DIR}/bin/geogrid" "${WPS_WORK_DIR}/geogrid.exe"
        ln -sf "${WPS_INSTALL_DIR}/bin/ungrib" "${WPS_WORK_DIR}/ungrib.exe"
        ln -sf "${WPS_INSTALL_DIR}/bin/metgrid" "${WPS_WORK_DIR}/metgrid.exe"
        ln -sf "${WPS_INSTALL_DIR}/bin/link_grib.csh" "${WPS_WORK_DIR}/link_grib.csh"
    elif [ -d "${WPS_SOURCE_DIR}" ]; then
        cp -r ${WPS_SOURCE_DIR}/* ${WPS_WORK_DIR}/
        check_status "复制WPS文件 (${WPS_SOURCE_DIR} → ${WPS_WORK_DIR})" || exit 1
        log_info "WPS源码文件列表:"
        ls -lh ${WPS_WORK_DIR}/ | head -15
    else
        log_error "WPS源码目录不存在: ${WPS_SOURCE_DIR}"
        log_error "请检查 ${MODEL_DIR}/ 下是否有 WPSV4.2 文件夹"
        exit 1
    fi

    # 4. 准备 WRF 运行表
    log_info "准备WRF模型文件..."
    if [ "$WRF_RUNTIME" = "macos" ]; then
        if [ ! -d "${WRF_INSTALL_DIR}/run" ] || [ ! -x "${WRF_INSTALL_DIR}/bin/real" ]; then
            log_error "macOS WRF 安装不完整: ${WRF_INSTALL_DIR}"
            exit 1
        fi
        cp -R "${WRF_INSTALL_DIR}/run/." "${WRF_WORK_DIR}/run/"
        ln -sf "${WRF_INSTALL_DIR}/bin/real" "${WRF_WORK_DIR}/run/real.exe"
        ln -sf "${WRF_INSTALL_DIR}/bin/wrf" "${WRF_WORK_DIR}/run/wrf.exe"
    elif [ -d "${WRF_SOURCE_DIR}" ]; then
        cp -r ${WRF_SOURCE_DIR}/* ${WRF_WORK_DIR}/
        check_status "复制WRF文件 (${WRF_SOURCE_DIR} → ${WRF_WORK_DIR})" || exit 1
        log_info "WRF源码文件列表:"
        ls -lh ${WRF_WORK_DIR}/ | head -15
    else
        log_error "WRF源码目录不存在: ${WRF_SOURCE_DIR}"
        log_error "请检查 ${MODEL_DIR}/ 下是否有 WRFV4.5.2 文件夹"
        exit 1
    fi

    # 检查WPS可执行文件
    log_info "检查WPS可执行文件..."
    for exe in geogrid.exe ungrib.exe metgrid.exe; do
        if [ -f "${WPS_WORK_DIR}/${exe}" ]; then
            log_info "  ✓ 找到: ${exe}"
        else
            log_warn "  ✗ 未找到: ${exe} (可能需要编译)"
        fi
    done

    # 检查WRF可执行文件
    log_info "检查WRF可执行文件..."
    for exe in real.exe wrf.exe; do
        if [ -f "${WRF_WORK_DIR}/run/${exe}" ]; then
            log_info "  ✓ 找到: ${exe}"
        else
            log_warn "  ✗ 未找到: ${exe} (可能需要编译)"
        fi
    done

    log_info "环境搭建完成！"
}

#===============================================================================
# 步骤3: WPS处理
#===============================================================================
step3_wps_processing() {
    log_step "步骤3: WPS处理 - 运行geogrid、ungrib、metgrid"

    log_info "加载运行环境..."
    load_runtime_environment

    local geog_topo_dir="topo_gmted2010_30s"
    if [ "${WRF_GEOG_DATA_RES:-default}" = "lowres" ]; then
        geog_topo_dir="topo_gmted2010_5m"
    fi
    if [ "$WRF_RUNTIME" = "macos" ] && [ ! -f "${GEOG_DATA_PATH}/${geog_topo_dir}/index" ]; then
        log_error "WPS 静态地理数据不完整: 缺少 ${GEOG_DATA_PATH}/${geog_topo_dir}/index"
        log_error "请安装官方 mandatory static data，或将完整 WPS_GEOG 路径设置为 GEOG_DATA_PATH"
        exit 1
    fi

    cd ${WPS_WORK_DIR}
    log_info "当前工作目录: $(pwd)"

    local max_dom=${WRF_MAX_DOM:-2}
    local WPS_START_DATES WPS_END_DATES WPS_PARENT_IDS WPS_GRID_RATIOS WPS_I_STARTS WPS_J_STARTS
    local WPS_E_WE WPS_E_SN WPS_GEOG_RES
    WPS_START_DATES=$(csv_repeat "'${START_YEAR}-${START_MONTH}-${START_DAY}_${START_HOUR}:00:00'")
    WPS_END_DATES=$(csv_repeat "'${END_YEAR}-${END_MONTH}-${END_DAY}_${END_HOUR}:00:00'")
    WPS_PARENT_IDS=$(csv_parent_ids_wps)
    WPS_GRID_RATIOS=$(csv_grid_ratios)
    WPS_I_STARTS=$(csv_parent_starts i)
    WPS_J_STARTS=$(csv_parent_starts j)
    WPS_E_WE=$(csv_join_domains WRF_E_WE 100)
    WPS_E_SN=$(csv_join_domains WRF_E_SN 80)
    WPS_GEOG_RES=$(csv_repeat "'${WRF_GEOG_DATA_RES:-default}'")
    WRF_GFS_FILE_INTERVAL_HOURS=${WRF_GFS_FILE_INTERVAL_HOURS:-6}
    WRF_INTERVAL_SECONDS=$((10#$WRF_GFS_FILE_INTERVAL_HOURS * 3600))
    log_info "嵌套层数: ${max_dom}, parent_grid_ratio: ${WPS_GRID_RATIOS}"

    # 3.1 创建namelist.wps配置文件
    log_info "创建namelist.wps配置文件..."
    cat > namelist.wps << WPS_EOF
&share
 wrf_core             = 'ARW'
 max_dom              = ${max_dom}
 start_date           = ${WPS_START_DATES}
 end_date             = ${WPS_END_DATES}
 interval_seconds     = ${WRF_INTERVAL_SECONDS}
 io_form_geogrid      = 2
 debug_level          = 0
/

&geogrid
 parent_id            = ${WPS_PARENT_IDS}
 parent_grid_ratio    = ${WPS_GRID_RATIOS}
 i_parent_start       = ${WPS_I_STARTS}
 j_parent_start       = ${WPS_J_STARTS}
 e_we                 = ${WPS_E_WE}
 e_sn                 = ${WPS_E_SN}
 geog_data_res        = ${WPS_GEOG_RES}
 dx                   = ${WRF_DX_D01:-9000}
 dy                   = ${WRF_DY_D01:-9000}
 map_proj             = 'lambert'
 ref_lat              = ${REF_LAT}
 ref_lon              = ${REF_LON}
 truelat1             = ${REF_LAT}
 truelat2             = ${REF_LAT}
 pole_lat             = 90
 pole_lon             = 0
 stand_lon            = ${REF_LON}
 geog_data_path       = '${GEOG_DATA_PATH}'
 opt_geogrid_tbl_path = './geogrid/'
/

&ungrib
 out_format           = 'WPS'
 prefix               = 'FILE'
/

&metgrid
 fg_name              = 'FILE'
 io_form_metgrid      = 2
 opt_metgrid_tbl_path = './metgrid'
/
WPS_EOF
    check_status "创建namelist.wps" || exit 1
    log_info "namelist.wps创建完成"

    # 3.2 链接模拟时段对应的数据
    local link_count=0
    if [ "${WRF_DATA_SOURCE:-era5}" = "gfs" ]; then
        log_info "链接GFS缓存数据..."
        local gfs_date="${WRF_GFS_DATE:-}"
        local gfs_hour="${WRF_GFS_HOUR:-}"
        local forecast_hours="${WRF_GFS_FORECAST_HOURS:-}"
        if [ -z "$gfs_date" ] || [ -z "$gfs_hour" ] || [ -z "$forecast_hours" ]; then
            log_error "缺少 Web 端选择的 GFS cycle/forecast hour 信息"
            exit 1
        fi
        gfs_hour=$(fmt2 "$gfs_hour")
        local gfs_root="${WRF_GFS_CACHE_ROOT:-${USER_HOME}/Data/GFS}"
        local gfs_dir="${gfs_root}/${gfs_date}${gfs_hour}"
        if [ ! -d "$gfs_dir" ]; then
            log_error "GFS缓存目录不存在: ${gfs_dir}"
            exit 1
        fi
        for fh in ${forecast_hours}; do
            fh=$(printf "%03d" "$((10#$fh))")
            local file="${gfs_dir}/gfs.t${gfs_hour}z.pgrb2.0p25.f${fh}"
            if [ -f "$file" ]; then
                ln -sf "$file" "$(basename "$file")"
                link_count=$((link_count + 1))
            else
                log_error "GFS缓存文件不存在: ${file}"
                exit 1
            fi
        done
        log_info "共链接 ${link_count} 个GFS文件"
        if [ "$link_count" -eq 0 ]; then
            log_error "没有找到GFS缓存文件: ${gfs_dir}"
            exit 1
        fi
    else
        log_info "链接模拟时段对应的ERA5数据..."

        # 遍历年份/月份目录，链接与模拟时段匹配的数据
        local cur_year=$START_YEAR
        while [ "$cur_year" -le "$END_YEAR" ]; do
        local start_m=$((10#$START_MONTH))
        local end_m=$((10#$END_MONTH))
        if [ "$cur_year" -eq "$START_YEAR" ] && [ "$cur_year" -eq "$END_YEAR" ]; then
            # 同年
            first_month=$start_m
            last_month=$end_m
        elif [ "$cur_year" -eq "$START_YEAR" ]; then
            first_month=$start_m
            last_month=12
        elif [ "$cur_year" -eq "$END_YEAR" ]; then
            first_month=1
            last_month=$end_m
        else
            first_month=1
            last_month=12
        fi

        local cur_month=$first_month
        while [ "$cur_month" -le "$last_month" ]; do
            local month_str=$(fmt2 "$cur_month")
            local data_dir="${ERA5_DATA_DIR}/${cur_year}/${month_str}"
            if [ -d "$data_dir" ]; then
                log_info "  链接 ${cur_year}/${month_str} 的数据..."
                for file in ${data_dir}/*; do
                    if [ -f "$file" ] || [ -L "$file" ]; then
                        ln -sf "$file" "$(basename "$file")"
                        link_count=$((link_count + 1))
                    fi
                done
            else
                log_warn "  ${data_dir} 不存在，跳过"
            fi
            cur_month=$((cur_month + 1))
        done
            cur_year=$((cur_year + 1))
        done

        log_info "共链接 ${link_count} 个数据文件"
        if [ "$link_count" -eq 0 ]; then
            log_error "没有找到模拟时段对应的ERA5数据！"
            log_error "请确认 ${ERA5_DATA_DIR}/ 下是否有对应年月的数据"
            exit 1
        fi
    fi
    log_info "当前目录中的GRIB文件:"
    ls -lh *.grb* *.grib* *.nc 2>/dev/null | head -10

    # 3.3 设置Vtable (根据数据源选择)
    log_info "设置Vtable链接..."
    if [ "${WRF_DATA_SOURCE:-era5}" = "gfs" ]; then
        if [ -f "ungrib/Variable_Tables/Vtable.GFS" ]; then
            ln -sf ungrib/Variable_Tables/Vtable.GFS Vtable
            log_info "Vtable设置完成 (GFS)"
        else
            log_warn "未找到 Vtable.GFS，回退到 ERA-interim"
            ln -sf ungrib/Variable_Tables/Vtable.ERA-interim.pl Vtable
        fi
    elif [ -f "ungrib/Variable_Tables/Vtable.ERA-interim.pl" ]; then
        ln -sf ungrib/Variable_Tables/Vtable.ERA-interim.pl Vtable
        log_info "Vtable设置完成 (ERA-interim)"
    elif [ -f "ungrib/Variable_Tables/Vtable.ECMWF" ]; then
        ln -sf ungrib/Variable_Tables/Vtable.ECMWF Vtable
        log_info "Vtable设置完成 (ECMWF)"
    else
        log_warn "未找到标准Vtable，请手动设置"
    fi

    # 3.4 运行link_grib.csh
    log_info "运行link_grib.csh处理GRIB文件为标准命名格式..."
    if [ -f "link_grib.csh" ]; then
        # 只传递实际的GRIB文件，避免链接到 . 和 ..
        local grib_files=()
        for f in *.grb *.grib *.grb2 *.grib2 *.pgrb2 *pgrb2* *.GRB *.GRIB; do
            if [ -f "$f" ]; then
                grib_files+=("$f")
            fi
        done

        if [ ${#grib_files[@]} -eq 0 ]; then
            log_error "当前目录没有找到GRIB数据文件，无法运行link_grib.csh"
            log_error "请确认步骤1的数据链接是否成功，或手动检查数据文件"
            exit 1
        fi

        log_info "找到 ${#grib_files[@]} 个GRIB文件，运行link_grib.csh..."
        ./link_grib.csh "${grib_files[@]}" 2>/dev/null
        check_status "link_grib.csh执行" || log_warn "link_grib.csh执行异常"
    else
        log_error "link_grib.csh不存在"
        exit 1
    fi

    log_info "GRIBFILE链接:"
    ls -lh GRIBFILE.* 2>/dev/null | head -10

    # 3.5 运行geogrid.exe。tee 将实时日志转发给本机 Web 任务页；pipefail
    # 会保留可执行程序的真实退出状态。
    log_info "运行geogrid.exe (地理数据插值)..."
    if [ -f "./geogrid.exe" ]; then
        ./geogrid.exe 2>&1 | tee geogrid.log
        check_status "geogrid.exe执行" || {
            log_error "geogrid.exe执行失败，查看日志:"
            tail -20 geogrid.log
            exit 1
        }
        for lvl in $(seq 1 "$max_dom"); do
            local geo_file
            geo_file=$(printf "geo_em.d%02d.nc" "$lvl")
            if [ ! -f "$geo_file" ]; then
                log_error "geogrid.exe 未生成 ${geo_file}，查看日志:"
                tail -30 geogrid.log
                exit 1
            fi
        done
        log_info "geogrid输出保存至: geogrid.log"
    else
        log_error "geogrid.exe不存在，请先编译WPS"
        exit 1
    fi

    # 3.6 运行ungrib.exe
    log_info "运行ungrib.exe (解码GRIB数据)..."
    if [ -f "./ungrib.exe" ]; then
        ./ungrib.exe 2>&1 | tee ungrib.log
        check_status "ungrib.exe执行" || {
            log_error "ungrib.exe执行失败，查看日志:"
            tail -20 ungrib.log
            exit 1
        }
        log_info "ungrib输出保存至: ungrib.log"
    else
        log_error "ungrib.exe不存在，请先编译WPS"
        exit 1
    fi

    # 3.7 运行metgrid.exe
    log_info "运行metgrid.exe (气象数据插值)..."
    if [ -f "./metgrid.exe" ]; then
        ./metgrid.exe 2>&1 | tee metgrid.log
        check_status "metgrid.exe执行" || {
            log_error "metgrid.exe执行失败，查看日志:"
            tail -20 metgrid.log
            exit 1
        }
        for lvl in $(seq 1 "$max_dom"); do
            local met_file
            met_file=$(printf "met_em.d%02d.*" "$lvl")
            if ! compgen -G "$met_file" >/dev/null; then
                log_error "metgrid.exe 未生成 D0${lvl} 的 met_em 文件，查看日志:"
                tail -30 metgrid.log
                exit 1
            fi
        done
        log_info "metgrid输出保存至: metgrid.log"
    else
        log_error "metgrid.exe不存在，请先编译WPS"
        exit 1
    fi

    # 检查输出
    log_info "检查WPS输出文件 (met_em.*)..."
    if ls met_em.d0* 1> /dev/null 2>&1; then
        log_info "成功生成的met_em文件:"
        ls -lh met_em.d0*
    else
        log_error "未生成met_em文件，WPS执行可能失败"
        log_error "请检查日志: geogrid.log, ungrib.log, metgrid.log"
        exit 1
    fi

    log_info "WPS处理完成！"
}

#===============================================================================
# 步骤4: WRF运行
#===============================================================================
step4_wrf_running() {
    log_step "步骤4: WRF运行 - 运行real.exe和wrf.exe"

    log_info "加载运行环境..."
    load_runtime_environment

    cd ${WRF_WORK_DIR}/run
    log_info "当前工作目录: $(pwd)"

    local max_dom=${WRF_MAX_DOM:-1}
    local WRF_GRID_RATIOS
    WRF_GRID_RATIOS=$(csv_grid_ratios)
    if [ "$max_dom" -gt 1 ]; then
        for lvl in $(seq 2 "$max_dom"); do
            local parent_dx child_dx
            parent_dx=$(domain_value "WRF_DX" $((lvl - 1)) 27000)
            child_dx=$(domain_value "WRF_DX" "$lvl" 9000)
            if [ "$child_dx" -le 0 ] || [ $(( parent_dx % child_dx )) -ne 0 ]; then
                log_error "无效嵌套分辨率: D0$((lvl - 1))=${parent_dx}m, D0${lvl}=${child_dx}m"
                exit 1
            fi
        done
    fi
    log_info "WRF嵌套层数: ${max_dom}, parent_grid_ratio: ${WRF_GRID_RATIOS}"

    # 4.1 链接WPS生成的met_em文件
    log_info "链接WPS输出文件到WRF运行目录..."
    ln -sf ${WPS_WORK_DIR}/met_em.* .
    log_info "met_em文件链接完成:"
    ls -lh met_em.d0* 2>/dev/null

    # 4.2 动态计算运行时长 (end - start)，跨平台 date
    log_info "计算运行时长..."
    start_epoch=$(date_to_epoch "${START_YEAR}-${START_MONTH}-${START_DAY} ${START_HOUR}:00:00")
    end_epoch=$(date_to_epoch "${END_YEAR}-${END_MONTH}-${END_DAY} ${END_HOUR}:00:00")
    if [ "${start_epoch}" = "0" ] || [ "${end_epoch}" = "0" ]; then
        # date_to_epoch 失败时回退：用日期差值估算天数
        RUN_DAYS=$(( (END_YEAR - START_YEAR) * 365 + (END_MONTH - START_MONTH) * 30 + (END_DAY - START_DAY) ))
        RUN_HOURS=$(( END_HOUR - START_HOUR ))
        RUN_MINUTES=0
        RUN_SECONDS=0
        diff_seconds=$(( RUN_DAYS * 86400 + RUN_HOURS * 3600 ))
        log_warn "日期计算回退到估算模式: ${RUN_DAYS}天 ${RUN_HOURS}时"
    else
        diff_seconds=$((end_epoch - start_epoch))
        RUN_DAYS=$((diff_seconds / 86400))
        RUN_HOURS=$(((diff_seconds % 86400) / 3600))
        RUN_MINUTES=$(((diff_seconds % 3600) / 60))
        RUN_SECONDS=$((diff_seconds % 60))
    fi
    log_info "运行时长: ${RUN_DAYS}天 ${RUN_HOURS}时 ${RUN_MINUTES}分 ${RUN_SECONDS}秒 (${diff_seconds}s)"

    # 4.3 动态计算 time_step (CFL: time_step ≤ 6×dx(km)，取 5×dx 更稳健)
    WRF_DX=${WRF_DX:-9000}
    DX_OUTER_KM=$(( ${WRF_DX} / 1000 ))
    TIME_STEP=$((5 * DX_OUTER_KM))
    log_info "外层分辨率: ${WRF_DX}m, time_step: ${TIME_STEP}s (5×${DX_OUTER_KM}km)"

    # 4.4 创建namelist.input配置文件
    log_info "创建namelist.input配置文件..."
    local WRF_START_YEARS WRF_START_MONTHS WRF_START_DAYS WRF_START_HOURS
    local WRF_END_YEARS WRF_END_MONTHS WRF_END_DAYS WRF_END_HOURS
    local WRF_BOOL_TRUE WRF_HISTORY WRF_E_WE WRF_E_SN WRF_E_VERT WRF_DX_CSV WRF_DY_CSV
    local WRF_GRID_IDS WRF_PARENT_IDS WRF_I_STARTS WRF_J_STARTS WRF_SPECIFIED WRF_NESTED
    local WRF_MP WRF_CU WRF_RA_LW WRF_RA_SW WRF_PBL WRF_SFCLAY WRF_SURFACE WRF_RADT WRF_URBAN
    WRF_START_YEARS=$(csv_repeat "${START_YEAR}")
    WRF_START_MONTHS=$(csv_repeat "${START_MONTH}")
    WRF_START_DAYS=$(csv_repeat "${START_DAY}")
    WRF_START_HOURS=$(csv_repeat "${START_HOUR}")
    WRF_END_YEARS=$(csv_repeat "${END_YEAR}")
    WRF_END_MONTHS=$(csv_repeat "${END_MONTH}")
    WRF_END_DAYS=$(csv_repeat "${END_DAY}")
    WRF_END_HOURS=$(csv_repeat "${END_HOUR}")
    WRF_BOOL_TRUE=$(csv_repeat ".true.")
    WRF_HISTORY=$(csv_repeat "60")
    WRF_E_WE=$(csv_join_domains WRF_E_WE 100)
    WRF_E_SN=$(csv_join_domains WRF_E_SN 80)
    WRF_E_VERT=$(csv_repeat "38")
    WRF_DX_CSV=$(csv_join_domains WRF_DX 27000)
    WRF_DY_CSV=$(csv_join_domains WRF_DY 27000)
    WRF_GRID_IDS=$(csv_grid_ids)
    WRF_PARENT_IDS=$(csv_parent_ids_wrf)
    WRF_I_STARTS=$(csv_parent_starts i)
    WRF_J_STARTS=$(csv_parent_starts j)
    WRF_SPECIFIED=$(csv_nested_flags ".true." ".false.")
    WRF_NESTED=$(csv_nested_flags ".false." ".true.")
    WRF_MP=$(csv_repeat "${WRF_MP_PHYSICS:-8}")
    WRF_CU=$(csv_repeat "${WRF_CU_PHYSICS:-0}")
    WRF_RA_LW=$(csv_repeat "${WRF_RA_LW_PHYSICS:-4}")
    WRF_RA_SW=$(csv_repeat "${WRF_RA_SW_PHYSICS:-4}")
    WRF_PBL=$(csv_repeat "${WRF_BL_PBL_PHYSICS:-1}")
    WRF_SFCLAY=$(csv_repeat "${WRF_SF_SFCLAY_PHYSICS:-1}")
    WRF_SURFACE=$(csv_repeat "${WRF_SF_SURFACE_PHYSICS:-2}")
    WRF_RADT=$(csv_repeat "${WRF_RADT:-5}")
    WRF_URBAN=$(csv_repeat "${WRF_SF_URBAN_PHYSICS:-0}")
    WRF_GFS_FILE_INTERVAL_HOURS=${WRF_GFS_FILE_INTERVAL_HOURS:-6}
    WRF_INTERVAL_SECONDS=$((10#$WRF_GFS_FILE_INTERVAL_HOURS * 3600))
    WRF_ASSIMILATION_SCHEME=${WRF_ASSIMILATION_SCHEME:-off}
    local WRF_GRID_FDDA WRF_FDDA_END_H WRF_GUV WRF_GT WRF_GQ
    if [ "$WRF_ASSIMILATION_SCHEME" = "off" ]; then
        WRF_GRID_FDDA=$(csv_repeat "0")
        WRF_FDDA_END_H=$(csv_repeat "0")
    else
        WRF_GRID_FDDA=$(csv_repeat "${WRF_ASSIM_GRID_FDDA:-1}")
        WRF_FDDA_END_H=$(csv_repeat "$((RUN_DAYS * 24 + RUN_HOURS))")
    fi
    WRF_GUV=$(csv_repeat "${WRF_ASSIM_GUV:-0.0}")
    WRF_GT=$(csv_repeat "${WRF_ASSIM_GT:-0.0}")
    WRF_GQ=$(csv_repeat "${WRF_ASSIM_GQ:-0.0}")
    cat > namelist.input << WRF_EOF
&time_control
 run_days                            = ${RUN_DAYS},
 run_hours                           = ${RUN_HOURS},
 run_minutes                         = ${RUN_MINUTES},
 run_seconds                         = ${RUN_SECONDS},
 start_year                          = ${WRF_START_YEARS},
 start_month                         = ${WRF_START_MONTHS},
 start_day                           = ${WRF_START_DAYS},
 start_hour                          = ${WRF_START_HOURS},
 start_minute                        = 00, 00,
 start_second                        = 00, 00,
 end_year                            = ${WRF_END_YEARS},
 end_month                           = ${WRF_END_MONTHS},
 end_day                             = ${WRF_END_DAYS},
 end_hour                            = ${WRF_END_HOURS},
 end_minute                          = 00, 00,
 end_second                          = 00, 00,
 interval_seconds                    = ${WRF_INTERVAL_SECONDS},
 input_from_file                     = ${WRF_BOOL_TRUE},
 history_interval                    = ${WRF_HISTORY},
 frames_per_outfile                  = $(csv_repeat "1"),
 restart                             = .false.,
 restart_interval                    = 7200,
 io_form_history                     = 2,
 io_form_restart                     = 2,
 io_form_input                       = 2,
 io_form_boundary                    = 2,
 debug_level                         = 0
 /

&domains
 time_step                           = ${TIME_STEP},
 time_step_fract_num                 = 0,
 time_step_fract_den                 = 1,
 max_dom                             = ${max_dom},
 e_we                                = ${WRF_E_WE},
 e_sn                                = ${WRF_E_SN},
 e_vert                              = ${WRF_E_VERT},
 p_top_requested                     = 5000,
 num_metgrid_levels                  = ${WRF_NUM_METGRID_LEVELS:-38},
 num_metgrid_soil_levels             = 4,
 dx                                  = ${WRF_DX_CSV},
 dy                                  = ${WRF_DY_CSV},
 grid_id                             = ${WRF_GRID_IDS},
 parent_id                           = ${WRF_PARENT_IDS},
 i_parent_start                      = ${WRF_I_STARTS},
 j_parent_start                      = ${WRF_J_STARTS},
 parent_grid_ratio                   = ${WRF_GRID_RATIOS},
 parent_time_step_ratio              = ${WRF_GRID_RATIOS},
 feedback                            = 1,
 smooth_option                       = 0
 /

&physics
 mp_physics                          = ${WRF_MP},
 cu_physics                          = ${WRF_CU},
 ra_lw_physics                       = ${WRF_RA_LW},
 ra_sw_physics                       = ${WRF_RA_SW},
 bl_pbl_physics                      = ${WRF_PBL},
 sf_sfclay_physics                   = ${WRF_SFCLAY},
 sf_surface_physics                  = ${WRF_SURFACE},
 radt                                = ${WRF_RADT},
 isfflx                              = 1,
 ifsnow                              = 0,
 icloud                              = 1,
 surface_input_source                = 1,
 num_soil_layers                     = ${WRF_NUM_SOIL_LAYERS:-4},
 num_land_cat                        = ${WRF_NUM_LAND_CAT:-21},
 sf_urban_physics                    = ${WRF_URBAN}
 /

&dynamics
 hybrid_opt                          = 2,
 w_damping                           = 0,
 diff_opt                            = 1,
 km_opt                              = 4,
 non_hydrostatic                     = ${WRF_BOOL_TRUE},
 moist_adv_opt                       = $(csv_repeat "1"),
 scalar_adv_opt                      = $(csv_repeat "1"),
 gwd_opt                             = 0
 /

&bdy_control
 spec_bdy_width                      = 5,
 specified                           = ${WRF_SPECIFIED},
 nested                              = ${WRF_NESTED}
 /

&fdda
 grid_fdda                           = ${WRF_GRID_FDDA},
 gfdda_inname                        = "wrffdda_d<domain>",
 gfdda_end_h                         = ${WRF_FDDA_END_H},
 gfdda_interval_m                    = $(csv_repeat "$((10#$WRF_GFS_FILE_INTERVAL_HOURS * 60))"),
 fgdt                                = $(csv_repeat "0"),
 if_no_pbl_nudging_uv                = $(csv_repeat "1"),
 if_no_pbl_nudging_t                 = $(csv_repeat "1"),
 if_no_pbl_nudging_q                 = $(csv_repeat "1"),
 if_zfac_uv                          = $(csv_repeat "0"),
 if_zfac_t                           = $(csv_repeat "0"),
 if_zfac_q                           = $(csv_repeat "0"),
 guv                                 = ${WRF_GUV},
 gt                                  = ${WRF_GT},
 gq                                  = ${WRF_GQ},
 if_ramping                          = 0,
 dtramp_min                          = 0.0
 /

&grib2
 /

&namelist_quilt
 nio_tasks_per_group                 = 0,
 nio_groups                          = 1
 /
WRF_EOF
    check_status "创建namelist.input" || exit 1
    log_info "namelist.input创建完成"
    rm -f real.log wrf.log rsl.out.* rsl.error.* wrfinput_d0* wrfbdy_d01

    # 4.5 运行real.exe
    log_info "运行real.exe (生成初始和边界条件)..."
    if [ -f "./real.exe" ]; then
        ./real.exe 2>&1 | tee real.log
        check_status "real.exe执行" || {
            log_error "real.exe执行失败，查看日志:"
            tail -20 real.log
            exit 1
        }
        log_info "real输出保存至: real.log"
    else
        log_error "real.exe不存在，请先编译WRF"
        exit 1
    fi

    # 检查real.exe输出
    log_info "检查real.exe输出文件..."
    for lvl in $(seq 1 "$max_dom"); do
        file=$(printf "wrfinput_d%02d" "$lvl")
        if [ -f "$file" ]; then
            log_info "  ✓ 找到: $file"
        else
            log_error "  ✗ 缺失: $file"
            exit 1
        fi
    done
    if [ ! -f "wrfbdy_d01" ]; then
        log_error "  ✗ 缺失: wrfbdy_d01"
        exit 1
    fi

    # 4.6 运行wrf.exe
    log_info "运行wrf.exe (开始数值模拟)..."
    local requested_mpi_processes="${WRF_MPI_PROCESSES:-4}"
    local mpi_processes
    mpi_processes=$(select_safe_mpi_processes "$requested_mpi_processes")
    log_info "使用MPI并行，进程数: ${mpi_processes}"
    if [ -f "./wrf.exe" ]; then
        # WRF 的逐步 Timing 与错误信息主要写入 rsl.error.0000，而非 stdout。
        # 使用有限的增量轮询转发日志。不要使用永久 tail -F 管道：杀掉外层
        # 子 shell 后，tail/sed 仍可能持有 Web 服务的 stdout，导致模型已经完成
        # 但后端永远等不到 EOF，无法进入 wrfout 归档和可视化阶段。
        mpirun -np "${mpi_processes}" ./wrf.exe > wrf.log 2>&1 &
        local wrf_pid=$!
        (
            local emitted_lines=0
            while ! [ -f rsl.error.0000 ]; do
                kill -0 "${wrf_pid}" 2>/dev/null || exit 0
                sleep 1
            done
            while kill -0 "${wrf_pid}" 2>/dev/null; do
                local current_lines
                current_lines=$(wc -l < rsl.error.0000 2>/dev/null || echo 0)
                if [ "${current_lines}" -gt "${emitted_lines}" ]; then
                    sed -n "$((emitted_lines + 1)),${current_lines}p" rsl.error.0000 | sed -u 's/^/[wrf-rsl] /'
                    emitted_lines=${current_lines}
                fi
                sleep 1
            done
            # mpirun 退出和最后一批日志落盘之间可能有极短延迟，退出前再补发一次。
            sleep 1
            local final_lines
            final_lines=$(wc -l < rsl.error.0000 2>/dev/null || echo 0)
            if [ "${final_lines}" -gt "${emitted_lines}" ]; then
                sed -n "$((emitted_lines + 1)),${final_lines}p" rsl.error.0000 | sed -u 's/^/[wrf-rsl] /'
            fi
        ) &
        local rsl_tail_pid=$!
        local wrf_exit=0
        wait "${wrf_pid}" || wrf_exit=$?
        wait "${rsl_tail_pid}" 2>/dev/null || true
        if [ "${wrf_exit}" -ne 0 ]; then
            log_error "wrf.exe执行失败，查看日志:"
            tail -30 wrf.log
            exit 1
        fi
        log_info "wrf输出保存至: wrf.log"
    else
        log_error "wrf.exe不存在，请先编译WRF"
        exit 1
    fi

    # 检查WRF输出
    log_info "检查WRF模拟结果..."
    if ls wrfout_d01_* 1> /dev/null 2>&1; then
        log_info "成功生成的WRF输出文件:"
        for lvl in $(seq 1 "$max_dom"); do
            dom=$(printf "d%02d" "$lvl")
            ls -lh wrfout_${dom}_* 2>/dev/null || log_warn "未找到 wrfout_${dom}_*"
        done
    else
        log_error "未生成wrfout文件，模拟可能失败"
        log_error "请检查wrf.log文件"
        exit 1
    fi

    log_info "WRF运行完成！"
}

#===============================================================================
# 主程序
#===============================================================================
main() {
    load_task_config
    STAGE_STATUS_FILE="${WORK_DIR}/stage_status_${TASK_TAG}.jsonl"
    : > "$STAGE_STATUS_FILE" 2>/dev/null || true
    echo -e "${BLUE}"
    echo "╔═══════════════════════════════════════════════════════════════════╗"
    echo "║                                                                   ║"
    echo "║              WRF 数值天气预报自动化处理流程                      ║"
    echo "║                                                                   ║"
    echo "║  主目录: ${USER_HOME}"
    echo "║  模拟时段: ${START_YEAR}-${START_MONTH}-${START_DAY} ${START_HOUR}:00 至 ${END_YEAR}-${END_MONTH}-${END_DAY} ${END_HOUR}:00"
    echo "║  任务标识: ${TASK_TAG}"
    echo "║  执行时间: $(date '+%Y-%m-%d %H:%M:%S')"
    echo "║                                                                   ║"
    echo "╚═══════════════════════════════════════════════════════════════════╝"
    echo -e "${NC}"

    # 确认执行（非交互模式跳过）
    if [ "${WRF_NONINTERACTIVE:-}" != "true" ]; then
        echo -e "${YELLOW}请确认以上配置信息无误${NC}"
        read -p "是否继续执行？(y/n): " -n 1 -r
        echo
        if [[ ! $REPLY =~ ^[Yy]$ ]]; then
            log_info "用户取消执行"
            exit 0
        fi
    fi

    # 记录开始时间
    local start_time=$(date +%s)
    write_stage "prepare" "running" "任务开始"

    # 预计算 epoch 时间戳 (跨平台，GFS 下载和 run_days 计算依赖)
    START_EPOCH=$(date_to_epoch "${START_YEAR}-${START_MONTH}-${START_DAY} ${START_HOUR}:00:00")
    END_EPOCH=$(date_to_epoch "${END_YEAR}-${END_MONTH}-${END_DAY} ${END_HOUR}:00:00")

    # 执行各个步骤 (根据数据源分发)
    if [ "${WRF_DATA_SOURCE:-era5}" = "gfs" ]; then
        log_info "数据源: GFS"
        write_stage "data" "running" "准备GFS数据"
        step1_gfs_data_preparation
    else
        log_info "数据源: ERA5"
        write_stage "data" "running" "准备ERA5数据"
        step1_data_preparation
    fi
    write_stage "data" "done" "数据准备完成"
    write_stage "workspace" "running" "创建工作目录"
    step2_environment_setup
    write_stage "workspace" "done" "工作目录完成"
    write_stage "wps" "running" "运行WPS"
    step3_wps_processing
    write_stage "wps" "done" "WPS完成"
    write_stage "wrf" "running" "运行real/wrf"
    step4_wrf_running
    write_stage "wrf" "done" "WRF完成"

    # 计算总耗时
    local end_time=$(date +%s)
    local duration=$((end_time - start_time))
    local hours=$((duration / 3600))
    local minutes=$(((duration % 3600) / 60))
    local seconds=$((duration % 60))

    # 最终总结
    echo -e "\n${GREEN}"
    echo "╔═══════════════════════════════════════════════════════════════════╗"
    echo "║                   所有步骤成功完成！                            ║"
    echo "║                                                                   ║"
    echo "║  总耗时: ${hours}时 ${minutes}分 ${seconds}秒                                    ║"
    echo "║                                                                   ║"
    echo "║  输出文件位置:                                                    ║"
    echo "║  ├── WPS输出: ${WPS_WORK_DIR}/met_em.*          ║"
    echo "║  ├── WRF输出: ${WRF_WORK_DIR}/run/wrfout_*      ║"
    echo "║  ├── 日志文件: ${LOGS_DIR}/                     ║"
    echo "║  └── 详细日志:                                                    ║"
    echo "║      ├── geogrid.log    - 地理数据插值日志                        ║"
    echo "║      ├── ungrib.log     - GRIB数据解码日志                        ║"
    echo "║      ├── metgrid.log    - 气象数据插值日志                        ║"
    echo "║      ├── real.log       - 初始条件生成日志                        ║"
    echo "║      └── wrf.log        - WRF模拟日志                             ║"
    echo "╚═══════════════════════════════════════════════════════════════════╝"
    echo -e "${NC}"

    # 保存完整日志
    # 日志归档仅为辅助信息。本机任务没有 nohup/wrf_run 日志时不能因 set -e
    # 被误判为模型失败，否则会阻断后续 wrfout 归档和可视化。
    cp ${WPS_WORK_DIR}/*.log ${LOGS_DIR}/ 2>/dev/null || true
    cp ${WRF_WORK_DIR}/run/*.log ${LOGS_DIR}/ 2>/dev/null || true
    cp "${WORK_DIR}/stage_status_${TASK_TAG}.jsonl" "${LOGS_DIR}/" 2>/dev/null || true
    cp "${WORK_DIR}/wrf_nohup_${TASK_TAG}.log" "${LOGS_DIR}/" 2>/dev/null || true
    cp "${WORK_DIR}/wrf_run_${TASK_TAG}.log" "${LOGS_DIR}/" 2>/dev/null || true
    log_info "所有日志已保存至: ${LOGS_DIR}/"
    write_stage "done" "done" "所有步骤成功完成"
}

#===============================================================================
# 脚本入口
#===============================================================================
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    trap 'write_stage "failed" "error" "脚本在第 ${LINENO} 行失败"' ERR
    main "$@"
fi
