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
START_YEAR=$(printf "%04d" $START_YEAR)
START_MONTH=$(printf "%02d" $START_MONTH)
START_DAY=$(printf "%02d" $START_DAY)
START_HOUR=$(printf "%02d" $START_HOUR)
END_YEAR=$(printf "%04d" $END_YEAR)
END_MONTH=$(printf "%02d" $END_MONTH)
END_DAY=$(printf "%02d" $END_DAY)
END_HOUR=$(printf "%02d" $END_HOUR)

# 生成带时间特征的工作目录后缀，用于区分不同任务
TASK_TAG="${START_YEAR}${START_MONTH}${START_DAY}_${END_YEAR}${END_MONTH}${END_DAY}_lat${REF_LAT}_lon${REF_LON}"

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
# 从 NOMADS 下载 GFS 0.25° 分析/预报数据
#===============================================================================
step1_gfs_data_preparation() {
    log_step "步骤1 (GFS): 从 NOMADS 下载 GFS 分析/预报数据"

    local gfs_dir="${USER_HOME}/Data/GFS"
    mkdir -p "$gfs_dir"

    # 确定 GFS cycle (取开始时间之前最近的 00/06/12/18Z)
    local sim_year=${START_YEAR}
    local sim_month=${START_MONTH}
    local sim_day=${START_DAY}
    local sim_hour=${START_HOUR}

    # GFS cycle 每天 4 个: 00, 06, 12, 18
    local cycle_hours=(00 06 12 18)
    local gfs_hour="00"
    for ch in 18 12 06 00; do
        if [ "${sim_hour}" -ge "${ch}" ]; then
            gfs_hour="${ch}"
            break
        fi
    done
    # 格式化 cycle 为 2 位，不足 2 位前面补 0
    gfs_hour=$(printf "%02d" $gfs_hour)
    local gfs_date="${sim_year}${sim_month}${sim_day}"

    log_info "GFS Cycle: ${gfs_date}/${gfs_hour}Z"

    # 计算需要的 forecast hours (从开始到结束)
    local total_hours=$(( (END_EPOCH - START_EPOCH) / 3600 ))
    if [ "${total_hours}" -lt 0 ]; then total_hours=$((total_hours + 24)); fi
    # 分析场(f000) + 每 3 小时预报
    local max_fhour=$(( total_hours + 6 ))  # 多下一些做缓冲

    # 计算经纬度范围 (区域中心 ± 约 3 度确保覆盖)
    local LAT_MIN LT_MAX LON_MIN LON_MAX
    LAT_MIN=$(echo "${REF_LAT} - 3" | bc 2>/dev/null || echo "$((REF_LAT - 3))")
    LAT_MAX=$(echo "${REF_LAT} + 3" | bc 2>/dev/null || echo "$((REF_LAT + 3))")
    LON_MIN=$(echo "${REF_LON} - 3" | bc 2>/dev/null || echo "$((REF_LON - 3))")
    LON_MAX=$(echo "${REF_LON} + 3" | bc 2>/dev/null || echo "$((REF_LON + 3))")

    log_info "下载区域: lat ${LAT_MIN}-${LAT_MAX}, lon ${LON_MIN}-${LON_MAX}"

    # 下载 GFS 数据 (使用 NOMADS 过滤器，服务器端子区域裁剪)
    local downloaded=0
    for fhour in $(seq 0 3 ${max_fhour}); do
        local fh=$(printf "%03d" $fhour)
        local outfile="${gfs_dir}/gfs.t${gfs_hour}z.pgrb2.0p25.f${fh}"
        if [ -f "$outfile" ] && [ -s "$outfile" ]; then
            log_info "  已存在: f${fh}"
            ((downloaded++))
            continue
        fi
        # NOMADS 下载 URL (子区域裁剪)
        local url="https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl"
        url="${url}?file=gfs.t${gfs_hour}z.pgrb2.0p25.f${fh}"
        url="${url}&subregion=&leftlon=${LON_MIN}&rightlon=${LON_MAX}"
        url="${url}&toplat=${LAT_MAX}&bottomlat=${LAT_MIN}"
        url="${url}&dir=%2Fgfs.${gfs_date}%2F${gfs_hour}%2Fatmos"

        log_info "  下载: f${fh} ..."
        if wget -q --timeout=30 -O "$outfile" "$url" 2>/dev/null; then
            if [ -s "$outfile" ]; then
                log_info "    ✓ f${fh} ($(du -h "$outfile" | cut -f1))"
                ((downloaded++))
            else
                log_warn "    ✗ f${fh} 文件为空，跳过"
                rm -f "$outfile"
            fi
        else
            log_warn "    ✗ f${fh} 下载失败，跳过"
            rm -f "$outfile"
        fi
    done

    log_info "GFS 数据准备完成: 共 ${downloaded} 个文件 → ${gfs_dir}/"

    # 链接到当前工作目录
    ln -sf ${gfs_dir}/gfs.t${gfs_hour}z.pgrb2.0p25.f* . 2>/dev/null
    log_info "GFS 文件已链接到当前工作目录"
}

#===============================================================================
# 步骤2: 环境搭建
# 创建带时间特征命名的 WRF/WPS 工作目录
#===============================================================================
step2_environment_setup() {
    log_step "步骤2: 环境搭建 - 加载环境、创建工作目录、复制模型源码"

    # 1. 先加载环境模块
    log_info "加载编译和运行环境模块..."
    if command -v module &> /dev/null; then
        log_info "模块系统可用，开始加载环境..."
        module purge
        module load intel
        module load hdf5
        module load netcdf
        module load jasper
        module load libpng
        module load zlib
        module load openmpi/4.1.4
        check_status "加载环境模块" || exit 1
        log_info "当前已加载的模块:"
        module list
    else
        log_warn "module命令不可用，请手动加载环境变量"
        log_info "需要加载: intel, hdf5, netcdf, jasper, libpng, zlib, openmpi/4.1.4"
    fi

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

    # 3. 检查并复制WPS源码
    log_info "复制WPS模型文件..."
    if [ -d "${WPS_SOURCE_DIR}" ]; then
        cp -r ${WPS_SOURCE_DIR}/* ${WPS_WORK_DIR}/
        check_status "复制WPS文件 (${WPS_SOURCE_DIR} → ${WPS_WORK_DIR})" || exit 1
        log_info "WPS源码文件列表:"
        ls -lh ${WPS_WORK_DIR}/ | head -15
    else
        log_error "WPS源码目录不存在: ${WPS_SOURCE_DIR}"
        log_error "请检查 ${MODEL_DIR}/ 下是否有 WPSV4.2 文件夹"
        exit 1
    fi

    # 4. 检查并复制WRF源码
    log_info "复制WRF模型文件..."
    if [ -d "${WRF_SOURCE_DIR}" ]; then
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

    # 加载环境模块
    log_info "加载环境模块..."
    module purge
    module load intel
    module load hdf5
    module load netcdf
    module load jasper
    module load libpng
    module load zlib
    module load openmpi/4.1.4

    cd ${WPS_WORK_DIR}
    log_info "当前工作目录: $(pwd)"

    # 3.1 创建namelist.wps配置文件
    log_info "创建namelist.wps配置文件..."
    cat > namelist.wps << WPS_EOF
&share
 wrf_core             = 'ARW'
 max_dom              = ${WRF_MAX_DOM:-2}
 start_date           = '${START_YEAR}-${START_MONTH}-${START_DAY}_${START_HOUR}:00:00', '${START_YEAR}-${START_MONTH}-${START_DAY}_${START_HOUR}:00:00'
 end_date             = '${END_YEAR}-${END_MONTH}-${END_DAY}_${END_HOUR}:00:00', '${END_YEAR}-${END_MONTH}-${END_DAY}_${END_HOUR}:00:00'
 interval_seconds     = 21600
 io_form_geogrid      = 2
 debug_level          = 0
/

&geogrid
 parent_id            = 1, 1
 parent_grid_ratio    = 1, ${WRF_PARENT_GRID_RATIO:-3}
 i_parent_start       = 1, ${WRF_I_PARENT_START:-6}
 j_parent_start       = 1, ${WRF_J_PARENT_START:-6}
 e_we                 = ${WRF_E_WE_D01:-21}, ${WRF_E_WE_D02:-31}
 e_sn                 = ${WRF_E_SN_D01:-19}, ${WRF_E_SN_D02:-25}
 geog_data_res        = 'default', 'default'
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

    # 3.2 链接模拟时段对应的ERA5数据
    log_info "链接模拟时段对应的ERA5数据..."
    local link_count=0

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
            local month_str=$(printf "%02d" $cur_month)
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
        for f in *.grb *.grib *.grb2 *.grib2 *.pgrb2 *.GRB *.GRIB; do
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

    # 3.5 运行geogrid.exe
    log_info "运行geogrid.exe (地理数据插值)..."
    if [ -f "./geogrid.exe" ]; then
        ./geogrid.exe > geogrid.log 2>&1
        check_status "geogrid.exe执行" || {
            log_error "geogrid.exe执行失败，查看日志:"
            tail -20 geogrid.log
            exit 1
        }
        log_info "geogrid输出保存至: geogrid.log"
    else
        log_error "geogrid.exe不存在，请先编译WPS"
        exit 1
    fi

    # 3.6 运行ungrib.exe
    log_info "运行ungrib.exe (解码GRIB数据)..."
    if [ -f "./ungrib.exe" ]; then
        ./ungrib.exe > ungrib.log 2>&1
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
        ./metgrid.exe > metgrid.log 2>&1
        check_status "metgrid.exe执行" || {
            log_error "metgrid.exe执行失败，查看日志:"
            tail -20 metgrid.log
            exit 1
        }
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

    # 加载环境模块
    log_info "加载环境模块..."
    module purge
    module load intel
    module load hdf5
    module load netcdf
    module load jasper
    module load libpng
    module load zlib
    module load openmpi/4.1.4

    cd ${WRF_WORK_DIR}/run
    log_info "当前工作目录: $(pwd)"

    # 4.1 链接WPS生成的met_em文件
    log_info "链接WPS输出文件到WRF运行目录..."
    ln -sf ${WPS_WORK_DIR}/met_em.* .
    log_info "met_em文件链接完成:"
    ls -lh met_em.d0* 2>/dev/null

    # 4.2 动态计算运行时长 (end - start)
    log_info "计算运行时长..."
    start_epoch=$(date -d "${START_YEAR}-${START_MONTH}-${START_DAY} ${START_HOUR}:00:00" +%s)
    end_epoch=$(date -d "${END_YEAR}-${END_MONTH}-${END_DAY} ${END_HOUR}:00:00" +%s)
    diff_seconds=$((end_epoch - start_epoch))
    RUN_DAYS=$((diff_seconds / 86400))
    RUN_HOURS=$(((diff_seconds % 86400) / 3600))
    RUN_MINUTES=$(((diff_seconds % 3600) / 60))
    RUN_SECONDS=$((diff_seconds % 60))
    log_info "运行时长: ${RUN_DAYS}天 ${RUN_HOURS}时 ${RUN_MINUTES}分 ${RUN_SECONDS}秒 (${diff_seconds}s)"

    # 4.3 动态计算 time_step (CFL: time_step ≤ 6×dx(km)，取 5×dx 更稳健)
    WRF_DX=${WRF_DX:-9000}
    DX_OUTER_KM=$(( ${WRF_DX} / 1000 ))
    TIME_STEP=$((5 * DX_OUTER_KM))
    log_info "外层分辨率: ${WRF_DX}m, time_step: ${TIME_STEP}s (5×${DX_OUTER_KM}km)"

    # 4.4 创建namelist.input配置文件
    log_info "创建namelist.input配置文件..."
    cat > namelist.input << WRF_EOF
&time_control
 run_days                            = ${RUN_DAYS},
 run_hours                           = ${RUN_HOURS},
 run_minutes                         = ${RUN_MINUTES},
 run_seconds                         = ${RUN_SECONDS},
 start_year                          = ${START_YEAR}, ${START_YEAR},
 start_month                         = ${START_MONTH}, ${START_MONTH},
 start_day                           = ${START_DAY}, ${START_DAY},
 start_hour                          = ${START_HOUR}, ${START_HOUR},
 start_minute                        = 00, 00,
 start_second                        = 00, 00,
 end_year                            = ${END_YEAR}, ${END_YEAR},
 end_month                           = ${END_MONTH}, ${END_MONTH},
 end_day                             = ${END_DAY}, ${END_DAY},
 end_hour                            = ${END_HOUR}, ${END_HOUR},
 end_minute                          = 00, 00,
 end_second                          = 00, 00,
 interval_seconds                    = 21600,
 input_from_file                     = .true., .true.,
 history_interval                    = 60, 60,
 frames_per_outfile                  = 1, 1,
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
 max_dom                             = ${WRF_MAX_DOM:-2},
 e_we                                = ${WRF_E_WE_D01:-21}, ${WRF_E_WE_D02:-31},
 e_sn                                = ${WRF_E_SN_D01:-19}, ${WRF_E_SN_D02:-25},
 e_vert                              = 38, 38,
 p_top_requested                     = 5000,
 num_metgrid_levels                  = ${WRF_NUM_METGRID_LEVELS:-38},
 num_metgrid_soil_levels             = 4,
 dx                                  = ${WRF_DX_D01:-9000}, ${WRF_DX_D02:-3000},
 dy                                  = ${WRF_DY_D01:-9000}, ${WRF_DY_D02:-3000},
 grid_id                             = 1, 2,
 parent_id                           = 0, 1,
 i_parent_start                      = 1, ${WRF_I_PARENT_START:-6},
 j_parent_start                      = 1, ${WRF_J_PARENT_START:-6},
 parent_grid_ratio                   = 1, ${WRF_PARENT_GRID_RATIO:-3},
 parent_time_step_ratio              = 1, ${WRF_PARENT_TIME_STEP_RATIO:-3},
 feedback                            = 1,
 smooth_option                       = 0
 /

&physics
 mp_physics                          = ${WRF_MP_PHYSICS:-8}, ${WRF_MP_PHYSICS:-8},
 cu_physics                          = ${WRF_CU_PHYSICS:-0}, ${WRF_CU_PHYSICS:-0},
 ra_lw_physics                       = ${WRF_RA_LW_PHYSICS:-4}, ${WRF_RA_LW_PHYSICS:-4},
 ra_sw_physics                       = ${WRF_RA_SW_PHYSICS:-4}, ${WRF_RA_SW_PHYSICS:-4},
 bl_pbl_physics                      = ${WRF_BL_PBL_PHYSICS:-1}, ${WRF_BL_PBL_PHYSICS:-1},
 sf_sfclay_physics                   = ${WRF_SF_SFCLAY_PHYSICS:-1}, ${WRF_SF_SFCLAY_PHYSICS:-1},
 sf_surface_physics                  = ${WRF_SF_SURFACE_PHYSICS:-2}, ${WRF_SF_SURFACE_PHYSICS:-2},
 radt                                = ${WRF_RADT:-5}, ${WRF_RADT:-5},
 isfflx                              = 1,
 ifsnow                              = 0,
 icloud                              = 1,
 surface_input_source                = 1,
 num_soil_layers                     = ${WRF_NUM_SOIL_LAYERS:-4},
 num_land_cat                        = ${WRF_NUM_LAND_CAT:-21},
 sf_urban_physics                    = ${WRF_SF_URBAN_PHYSICS:-0}, ${WRF_SF_URBAN_PHYSICS:-0}
 /

&dynamics
 hybrid_opt                          = 2,
 w_damping                           = 0,
 diff_opt                            = 1,
 km_opt                              = 4,
 non_hydrostatic                     = .true., .true.,
 moist_adv_opt                       = 1, 1,
 scalar_adv_opt                      = 1, 1,
 gwd_opt                             = 0
 /

&bdy_control
 spec_bdy_width                      = 5,
 specified                           = .true., .false.,
 nested                              = .false., .true.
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

    # 4.5 运行real.exe
    log_info "运行real.exe (生成初始和边界条件)..."
    if [ -f "./real.exe" ]; then
        ./real.exe > real.log 2>&1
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
    for file in wrfinput_d01 wrfinput_d02 wrfbdy_d01; do
        if [ -f "$file" ]; then
            log_info "  ✓ 找到: $file"
        else
            log_error "  ✗ 缺失: $file"
            exit 1
        fi
    done

    # 4.6 运行wrf.exe
    log_info "运行wrf.exe (开始数值模拟)..."
    log_info "使用MPI并行，进程数: 4"
    if [ -f "./wrf.exe" ]; then
        mpirun -np 4 ./wrf.exe > wrf.log 2>&1
        check_status "wrf.exe执行" || {
            log_error "wrf.exe执行失败，查看日志:"
            tail -30 wrf.log
            exit 1
        }
        log_info "wrf输出保存至: wrf.log"
    else
        log_error "wrf.exe不存在，请先编译WRF"
        exit 1
    fi

    # 检查WRF输出
    log_info "检查WRF模拟结果..."
    if ls wrfout_d01_* 1> /dev/null 2>&1; then
        log_info "成功生成的WRF输出文件:"
        ls -lh wrfout_d01_*
        ls -lh wrfout_d02_* 2>/dev/null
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

    # 预计算 epoch 时间戳 (GFS 下载和 run_days 计算依赖)
    START_EPOCH=$(date -d "${START_YEAR}-${START_MONTH}-${START_DAY} ${START_HOUR}:00:00" +%s)
    END_EPOCH=$(date -d "${END_YEAR}-${END_MONTH}-${END_DAY} ${END_HOUR}:00:00" +%s)

    # 执行各个步骤 (根据数据源分发)
    if [ "${WRF_DATA_SOURCE:-era5}" = "gfs" ]; then
        log_info "数据源: GFS (NOMADS)"
        step1_gfs_data_preparation
    else
        log_info "数据源: ERA5"
        step1_data_preparation
    fi
    step2_environment_setup
    step3_wps_processing
    step4_wrf_running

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
    cp ${WPS_WORK_DIR}/*.log ${LOGS_DIR}/ 2>/dev/null
    cp ${WRF_WORK_DIR}/run/*.log ${LOGS_DIR}/ 2>/dev/null
    log_info "所有日志已保存至: ${LOGS_DIR}/"
}

#===============================================================================
# 脚本入口
#===============================================================================
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
fi
