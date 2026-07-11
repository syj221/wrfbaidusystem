#!/usr/bin/env python3
"""WRF 域名计算工具 — outside-in 模式，逐层独立配置分辨率

参考 WRF Domain Wizard 设计：
- D01（最外层）分辨率根据数据源推荐（ERA5/GFS ~0.25° → 推荐 27km）
- 每层独立设置 dx，parent_grid_ratio = parent_dx / child_dx
- 子域网格数从父域推算，确保满足 WRF 嵌套比约束
"""

import math

# 数据源对应的推荐 D01 分辨率
DATA_SOURCE_RECOMMENDATIONS = {
    "era5": {"default_dx": 27000, "options": [27000, 15000, 9000]},
    "gfs":  {"default_dx": 27000, "options": [27000, 15000, 9000]},
}

# 每层可选的 dx 值 (m)
DOMAIN_DX_OPTIONS = {
    1: [27000, 15000, 9000],       # D01: 较粗分辨率
    2: [9000, 5000, 3000, 2000],   # D02
    3: [3000, 2000, 1000],         # D03
    4: [2000, 1000],               # D04
}

# 允许的嵌套比 (parent_dx / child_dx)
ALLOWED_GRID_RATIOS = {3, 5}


def recommend_dx_for_source(data_source="era5"):
    """根据数据源推荐 D01 分辨率"""
    rec = DATA_SOURCE_RECOMMENDATIONS.get(data_source, DATA_SOURCE_RECOMMENDATIONS["era5"])
    return rec["default_dx"], rec["options"]


def get_dx_options(level):
    """获取指定层级的可选 dx 值"""
    return DOMAIN_DX_OPTIONS.get(level, [1000])


def derive_grid_ratio(parent_dx, child_dx):
    """从父域和子域分辨率推算嵌套比。返回 (ratio, is_valid)"""
    if parent_dx <= child_dx:
        return 0, False
    ratio = parent_dx // child_dx
    # 允许一定误差（如 8997/3000 ≈ 3）
    if parent_dx % child_dx > child_dx * 0.1:
        ratio = round(parent_dx / child_dx)
    return ratio, ratio in ALLOWED_GRID_RATIOS


def compute_child_grid(parent_e_we, parent_e_sn, grid_ratio, padding=8):
    """
    从父域网格数和嵌套比推算子域网格数。
    确保满足 WRF 嵌套约束: (e_we - 1) % grid_ratio == 0

    Args:
        parent_e_we: 父域 EW 网格数
        parent_e_sn: 父域 NS 网格数
        grid_ratio: 嵌套比 (3 或 5)
        padding: 子域距父域边界的网格数（父域坐标系）

    Returns:
        dict: {e_we, e_sn, i_parent_start, j_parent_start}
    """
    # 子域内网格数 = 父域内网格数 / grid_ratio，减去 padding*2 的余量
    # 必须满足 (e_we - 1) 能被 grid_ratio 整除
    inner_ew = parent_e_we - 2 * padding
    inner_sn = parent_e_sn - 2 * padding

    # 向下取整到 grid_ratio 的倍数
    child_ew_m1 = (inner_ew // grid_ratio) * grid_ratio
    child_sn_m1 = (inner_sn // grid_ratio) * grid_ratio

    child_e_we = child_ew_m1 + 1
    child_e_sn = child_sn_m1 + 1

    # i/j_parent_start = padding + 1 (FORTRAN 1-indexed)，加上居中偏移
    offset_ew = (inner_ew - child_ew_m1) // 2
    offset_sn = (inner_sn - child_sn_m1) // 2
    i_parent_start = padding + 1 + offset_ew
    j_parent_start = padding + 1 + offset_sn

    return {
        "e_we": child_e_we,
        "e_sn": child_e_sn,
        "i_parent_start": i_parent_start,
        "j_parent_start": j_parent_start,
    }


def compute_domains_from_outer(d01_dx, d01_e_we=100, d01_e_sn=80,
                                inner_dx_list=None, center_lat=32.0, center_lon=119.0):
    """
    从最外层域 (D01) 开始，逐层向内推算所有域。

    Args:
        d01_dx: D01 分辨率 (m)
        d01_e_we: D01 EW 网格数 (默认 100)
        d01_e_sn: D01 NS 网格数 (默认 80)
        inner_dx_list: 内层分辨率列表 [d02_dx, d03_dx, ...]，None 表示自动推算
        center_lat/lon: 区域中心 (仅用于计算覆盖范围显示)

    Returns:
        list[dict]: 从 D01 到 D0N 的域名列表
    """
    domains = [{
        "dx": d01_dx,
        "dy": d01_dx,
        "e_we": d01_e_we,
        "e_sn": d01_e_sn,
        "i_parent_start": 1,
        "j_parent_start": 1,
        "parent_id": 0,
        "grid_ratio": 1,
    }]

    if not inner_dx_list:
        # 默认: D02 dx = D01_dx / 3
        inner_dx_list = [d01_dx // 3]

    for i, child_dx in enumerate(inner_dx_list):
        parent = domains[-1]
        ratio, valid = derive_grid_ratio(parent["dx"], child_dx)
        if not valid:
            # 自动修正 child_dx 到最近有效值
            adj_dx = parent["dx"] // 3
            if parent["dx"] // 5 in ALLOWED_GRID_RATIOS:
                adj_dx = parent["dx"] // 3  # 优先用 3
            ratio = parent["dx"] // adj_dx
            child_dx = adj_dx

        # 自适应 padding: 浅嵌套用 10，深嵌套用更小的 padding
        padding = max(6, 10 - i * 3)
        child = compute_child_grid(parent["e_we"], parent["e_sn"], ratio, padding=padding)
        child.update({
            "dx": child_dx,
            "dy": child_dx,
            "parent_id": i + 1,
            "grid_ratio": ratio,
        })
        domains.append(child)

    # 填充覆盖范围
    for d in domains:
        d["approx_ew_km"] = round((d["e_we"] - 1) * d["dx"] / 1000, 1)
        d["approx_ns_km"] = round((d["e_sn"] - 1) * d["dx"] / 1000, 1)

    return domains


def validate_domain_constraints(domains):
    """
    校验域名约束，返回警告列表。

    检查项:
    1. (e_we-1) % grid_ratio == 0 (嵌套比约束)
    2. 子域不能超出父域范围
    3. 嵌套比是 3 或 5
    """
    warnings = []

    for k in range(1, len(domains)):
        child = domains[k]
        parent = domains[k - 1]
        grid_ratio = child.get("grid_ratio", 3)

        # 嵌套比约束
        if (child["e_we"] - 1) % grid_ratio != 0:
            fixed_ew = ((child["e_we"] - 1) // grid_ratio + 1) * grid_ratio + 1
            warnings.append({
                "level": k + 1,
                "type": "nesting_ratio_ew",
                "msg": f"D0{k+1} e_we={child['e_we']} 不满足嵌套比 {grid_ratio} 约束，建议 {fixed_ew}",
            })
        if (child["e_sn"] - 1) % grid_ratio != 0:
            fixed_sn = ((child["e_sn"] - 1) // grid_ratio + 1) * grid_ratio + 1
            warnings.append({
                "level": k + 1,
                "type": "nesting_ratio_sn",
                "msg": f"D0{k+1} e_sn={child['e_sn']} 不满足嵌套比 {grid_ratio} 约束，建议 {fixed_sn}",
            })

        # 边界检查
        child_end_i = child["i_parent_start"] + child["e_we"] - 1
        child_end_j = child["j_parent_start"] + child["e_sn"] - 1
        if child_end_i > parent["e_we"]:
            warnings.append({
                "level": k + 1,
                "type": "boundary",
                "msg": f"D0{k+1} EW 边界超出 D0{k} 范围",
            })
        if child_end_j > parent["e_sn"]:
            warnings.append({
                "level": k + 1,
                "type": "boundary",
                "msg": f"D0{k+1} NS 边界超出 D0{k} 范围",
            })

        # 嵌套比检查
        ratio, valid = derive_grid_ratio(parent["dx"], child["dx"])
        if not valid:
            warnings.append({
                "level": k + 1,
                "type": "invalid_ratio",
                "msg": f"D0{k}→D0{k+1} 嵌套比 {ratio} 无效，仅支持 {ALLOWED_GRID_RATIOS}",
            })

    return warnings


def compute_time_step(dx_outer_m=27000):
    """
    根据最外层分辨率计算推荐的 time_step。
    CFL 条件: time_step(秒) ≤ 6 × dx(km)，取 5×dx 更稳健。
    """
    return 5 * (dx_outer_m // 1000)


if __name__ == "__main__":
    # 测试: D01=27km, D02=9km, D03=3km
    print("=== outside-in 域名计算 (ERA5 推荐 27km → 9km → 3km) ===")
    domains = compute_domains_from_outer(
        d01_dx=27000, d01_e_we=100, d01_e_sn=80,
        inner_dx_list=[9000, 3000],
    )
    for i, d in enumerate(domains):
        print(f"D0{i+1}: dx={d['dx']}m, e_we={d['e_we']}, e_sn={d['e_sn']}, "
              f"i_start={d['i_parent_start']}, j_start={d['j_parent_start']}, "
              f"ratio={d.get('grid_ratio','-')}, "
              f"范围≈{d['approx_ew_km']}×{d['approx_ns_km']}km")

    print(f"\ntime_step 推荐: {compute_time_step(domains[0]['dx'])}s")

    warnings = validate_domain_constraints(domains)
    if warnings:
        print("\n⚠️ 约束警告:")
        for w in warnings:
            print(f"  {w['msg']}")
    else:
        print("\n✓ 全部约束通过")

    # 测试推荐
    print(f"\nERA5 推荐: dx={recommend_dx_for_source('era5')[0]}m")
    print(f"GFS  推荐: dx={recommend_dx_for_source('gfs')[0]}m")
