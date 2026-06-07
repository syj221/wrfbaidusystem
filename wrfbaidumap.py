import argparse
import netCDF4 as nc
import numpy as np
import os
import json
import re
from datetime import datetime
from pyproj import Transformer


class WRFVisualizer:
    def __init__(self, api_key=''):
        self.current_data = {}
        self.api_key = api_key or '68jOM2M5FcMvsrgiGnZsh7kG3u6Uv2yv'
        # 颜色方案配置：每种气象变量使用对应的专业配色
        self.color_schemes = {
            'temperature': {
                'name': '温度',
                'colors': ['#0000ff', '#0044ff', '#0088ff', '#00ccff', '#00ffff',
                           '#44ffcc', '#88ff99', '#ccff66', '#ffff00', '#ffcc00',
                           '#ff9900', '#ff6600', '#ff3300', '#ff0000', '#cc0000'],
                'intervals': 15
            },
            'wind': {
                'name': '风速',
                'colors': ['#f7fbff', '#deebf7', '#c6dbef', '#9ecae1', '#6baed6',
                           '#4292c6', '#2171b5', '#08519c', '#08306b', '#061d44'],
                'intervals': 10
            },
            'pressure': {
                'name': '气压',
                'colors': ['#004c6d', '#006d92', '#008fb7', '#00b2d9', '#00d5f9',
                           '#6de3ff', '#b3f0ff', '#e6f9ff', '#fff9e6', '#ffd5b3',
                           '#ffb380', '#ff924d', '#ff6e1a', '#e65500', '#cc4c00'],
                'intervals': 15
            },
            'humidity': {
                'name': '湿度',
                'colors': ['#f7fbff', '#e3eef9', '#d0e2f2', '#b7d5e8', '#96c7df',
                           '#6baed6', '#4d97c7', '#3182bd', '#1d6da7', '#0a558c',
                           '#084081', '#08306b', '#062254', '#041a3e', '#021128'],
                'intervals': 15
            },
            'default': {
                'name': '默认',
                'colors': ['#313695', '#4575b4', '#74add1', '#abd9e9', '#e0f3f8',
                           '#ffffbf', '#fee090', '#fdae61', '#f46d43', '#d73027',
                           '#b31b1b', '#8b0000', '#660000', '#400000', '#200000'],
                'intervals': 15
            }
        }

    def find_wrf_files(self, directory):
        """查找目录中的所有WRF输出文件"""
        print(f"查找WRF文件: {directory}")

        if not os.path.exists(directory):
            print(f"错误: 目录不存在 - {directory}")
            return []

        wrf_files = []
        for file in os.listdir(directory):
            file_path = os.path.join(directory, file)
            if os.path.isfile(file_path) and (file.endswith('.nc') or file.startswith('wrfout')):
                wrf_files.append(file_path)
                print(f"找到: {file}")

        wrf_files.sort()
        print(f"共找到 {len(wrf_files)} 个WRF文件")
        return wrf_files

    def extract_single_file_data(self, wrf_file_path):
        """提取单个WRF文件的气象数据"""
        try:
            print(f"处理文件: {wrf_file_path}")
            file_data = {
                'file_path': wrf_file_path,
                'file_name': os.path.basename(wrf_file_path),
                'variables': {},
                'time_info': {}
            }

            with nc.Dataset(wrf_file_path) as wrf_file:
                # 提取时间信息
                time_str = self._extract_time_from_file(wrf_file, wrf_file_path)
                file_data['time_info']['time_str'] = time_str
                file_data['time_info']['timestamp'] = self._parse_time_string(time_str)
                print(f"时间: {time_str}")

                # 提取经纬度网格
                try:
                    lat_var = wrf_file.variables['XLAT']
                    lon_var = wrf_file.variables['XLONG']

                    if len(lat_var.shape) == 3:
                        lat_values = lat_var[0, :, :]
                        lon_values = lon_var[0, :, :]
                    else:
                        lat_values = lat_var[:]
                        lon_values = lon_var[:]

                    file_data['lat'] = np.array(lat_values)
                    file_data['lon'] = np.array(lon_values)
                    print(f"网格: {lat_values.shape}")

                except Exception as e:
                    print(f"经纬度提取失败: {e}")
                    return None

                # 提取气象变量
                useful_vars = ['T2', 'U10', 'V10', 'PSFC', 'Q2', 'RH', 'SLP']
                available_vars = list(wrf_file.variables.keys())
                selected_vars = [var for var in useful_vars if var in available_vars]

                if not selected_vars:
                    coord_vars = {'XLAT', 'XLONG', 'XLAT_U', 'XLONG_U', 'XLAT_V', 'XLONG_V',
                                  'Times', 'XTIME', 'RAINC', 'RAINNC', 'time_bounds'}
                    selected_vars = [var for var in available_vars if var not in coord_vars][:5]

                print(f"提取变量: {selected_vars}")

                for var_name in selected_vars:
                    if var_name in wrf_file.variables:
                        try:
                            var_data = wrf_file.variables[var_name]
                            if len(var_data.shape) == 3:
                                var_values = var_data[0, :, :]
                            else:
                                var_values = var_data[:]

                            var_values = np.array(var_values)
                            processed_data, units, description = self._standardize_units(var_name, var_values)

                            file_data['variables'][var_name] = {
                                'data': processed_data,
                                'units': units,
                                'description': description,
                                'shape': var_values.shape
                            }

                            print(f"  ✓ {var_name}: {units}, {np.nanmin(processed_data):.2f}~{np.nanmax(processed_data):.2f}")

                        except Exception as e:
                            print(f"  ✗ {var_name} 提取失败: {e}")

            return file_data if file_data['variables'] else None

        except Exception as e:
            print(f"文件处理失败: {e}")
            return None

    def _extract_time_from_file(self, wrf_file, file_path):
        """从WRF文件或文件名中提取时间字符串"""
        # 优先从Times变量读取
        if 'Times' in wrf_file.variables:
            times_var = wrf_file.variables['Times']
            try:
                if times_var.shape[0] > 0:
                    return b''.join(times_var[0]).decode('utf-8').strip()
            except:
                pass

        # 从文件名解析 (格式: wrfout_d01_YYYY-MM-DD_HH:MM:SS)
        file_name = os.path.basename(file_path)
        time_pattern = r'\d{4}-\d{2}-\d{2}[_ ]\d{2}:\d{2}:\d{2}'
        match = re.search(time_pattern, file_name)
        if match:
            return match.group()

        # 兜底：使用文件修改时间
        return datetime.fromtimestamp(os.path.getmtime(file_path)).strftime('%Y-%m-%d_%H:%M:%S')

    def _parse_time_string(self, time_str):
        """解析时间字符串为datetime对象"""
        try:
            if '_' in time_str and ':' in time_str:
                return datetime.strptime(time_str, '%Y-%m-%d_%H:%M:%S')
            elif len(time_str) == 10 and time_str[4] == '-' and time_str[7] == '-':
                return datetime.strptime(time_str, '%Y-%m-%d')
        except:
            pass
        return datetime.now()

    def process_multiple_files(self, directory_path):
        """批量处理多个WRF文件，合并为时间序列
        支持传入目录路径或文件路径列表"""
        wrf_files = directory_path if isinstance(directory_path, (list, tuple)) else self.find_wrf_files(directory_path)
        if not wrf_files:
            print("未找到WRF文件")
            return False

        print(f"\n开始处理 {len(wrf_files)} 个文件...")

        all_files_data = []
        for i, wrf_file in enumerate(wrf_files):
            print(f"\n[{i + 1}/{len(wrf_files)}] {os.path.basename(wrf_file)}")
            file_data = self.extract_single_file_data(wrf_file)
            if file_data:
                all_files_data.append(file_data)

        print(f"\n成功处理: {len(all_files_data)}/{len(wrf_files)} 个文件")

        if not all_files_data:
            return False

        # 按时间排序
        all_files_data.sort(key=lambda x: x['time_info']['timestamp'])

        return self._merge_to_time_series(all_files_data)

    def _merge_to_time_series(self, all_files_data):
        """将多个文件的数据合并为时间序列结构"""
        print("\n合并时间序列...")

        base_data = all_files_data[0]
        merged_data = {
            'file_name': f"merged_{len(all_files_data)}_files",
            'variables': {},
            'time_info': {
                'times': [d['time_info']['time_str'] for d in all_files_data],
                'num_times': len(all_files_data),
                'timestamps': [d['time_info']['timestamp'] for d in all_files_data]
            },
            'lat': base_data['lat'],
            'lon': base_data['lon']
        }

        # 检查网格一致性
        for i, data in enumerate(all_files_data[1:], 1):
            if data['lat'].shape != base_data['lat'].shape:
                print(f"警告: 文件 {i} 网格尺寸不一致，跳过合并")
                return False

        # 合并每个变量的所有时间步
        for var_name in base_data['variables'].keys():
            print(f"合并变量: {var_name}")

            all_times_data = []
            units = None
            description = None

            for data in all_files_data:
                if var_name in data['variables']:
                    var_data = data['variables'][var_name]['data']
                    all_times_data.append(var_data)
                    units = units or data['variables'][var_name]['units']
                    description = description or data['variables'][var_name]['description']
                else:
                    # 缺失数据用NaN填充
                    all_times_data.append(np.full_like(base_data['variables'][var_name]['data'], np.nan))

            # 计算全局范围
            all_values = np.concatenate([d.flatten() for d in all_times_data])
            valid = all_values[~np.isnan(all_values)]
            global_min, global_max = (np.min(valid), np.max(valid)) if len(valid) > 0 else (0, 1)

            color_scheme = self.get_color_scheme(var_name)

            merged_data['variables'][var_name] = {
                'all_times_data': all_times_data,
                'current_time_index': 0,
                'data': all_times_data[0],
                'units': units,
                'description': description,
                'min': float(global_min),
                'max': float(global_max),
                'num_times': len(all_times_data),
                'color_scheme': color_scheme
            }

        self.current_data = merged_data
        print(f"\n合并完成: {len(all_files_data)} 时间步, {len(merged_data['variables'])} 个变量")
        return True

    def _standardize_units(self, var_name, data):
        """将气象变量统一为标准单位"""
        data = np.array(data)

        if var_name == 'T2':  # 2米温度: K -> °C
            if np.nanmean(data) > 100:
                return data - 273.15, "°C", "2米温度"
            return data, "°C", "2米温度"

        elif var_name in ['U10', 'V10']:  # 10米风速分量
            return data, "m/s", f"10米{var_name[0]}风"

        elif var_name == 'PSFC':  # 地面气压: Pa -> hPa
            if np.nanmean(data) > 10000:
                return data / 100.0, "hPa", "地面气压"
            return data, "hPa", "地面气压"

        elif var_name == 'Q2':  # 2米比湿: kg/kg -> g/kg
            if np.nanmean(data) < 0.01:
                return data * 1000, "g/kg", "2米比湿"
            return data, "kg/kg", "2米比湿"

        elif var_name == 'RH':  # 相对湿度: 分数 -> 百分比
            if np.nanmax(data) <= 1.0:
                return data * 100, "%", "相对湿度"
            return data, "%", "相对湿度"

        elif var_name == 'SLP':  # 海平面气压: Pa -> hPa
            if np.nanmean(data) > 10000:
                return data / 100.0, "hPa", "海平面气压"
            return data, "hPa", "海平面气压"

        return data, "unknown", var_name

    def get_color_scheme(self, variable_name):
        """根据变量名自动选择颜色方案"""
        if 'T' in variable_name or '温度' in variable_name:
            return 'temperature'
        elif 'U' in variable_name or 'V' in variable_name or '风' in variable_name:
            return 'wind'
        elif 'P' in variable_name or '气压' in variable_name:
            return 'pressure'
        elif 'Q' in variable_name or 'RH' in variable_name or '湿' in variable_name:
            return 'humidity'
        return 'default'

    def get_advanced_color(self, value, variable):
        """根据数值和变量类型返回对应的颜色"""
        if not self.current_data or variable not in self.current_data['variables']:
            return '#808080'

        var_info = self.current_data['variables'][variable]
        min_val, max_val = var_info['min'], var_info['max']

        if min_val == max_val:
            return '#0000ff'

        # 归一化并映射到颜色数组
        normalized = np.clip((value - min_val) / (max_val - min_val), 0, 1)
        scheme = self.color_schemes[var_info['color_scheme']]
        colors = scheme['colors']

        idx = normalized * (len(colors) - 1)
        i_low, i_high = int(np.floor(idx)), int(np.ceil(idx))

        if i_low == i_high:
            return colors[i_low]

        # 颜色插值
        factor = idx - i_low
        return self._interpolate_color(colors[i_low], colors[i_high], factor)

    def _interpolate_color(self, color1, color2, factor):
        """在两个十六进制颜色之间线性插值"""

        def hex_to_rgb(hex_color):
            return tuple(int(hex_color[i:i + 2], 16) for i in (1, 3, 5))

        def rgb_to_hex(rgb):
            return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"

        r1, g1, b1 = hex_to_rgb(color1)
        r2, g2, b2 = hex_to_rgb(color2)

        r = int(r1 + (r2 - r1) * factor)
        g = int(g1 + (g2 - g1) * factor)
        b = int(b1 + (b2 - b1) * factor)

        return rgb_to_hex((r, g, b))

    def generate_color_gradient(self, variable):
        """生成颜色渐变条的HTML"""
        if variable not in self.current_data['variables']:
            return ""

        var_info = self.current_data['variables'][variable]
        scheme = self.color_schemes[var_info['color_scheme']]
        colors = scheme['colors']

        # 构建CSS渐变
        stops = ', '.join([f'{c} {i / (len(colors) - 1) * 100:.1f}%' for i, c in enumerate(colors)])

        min_val, max_val = var_info['min'], var_info['max']
        steps = 7
        step_values = [min_val + (max_val - min_val) * i / (steps - 1) for i in range(steps)]
        steps_html = ''.join([f'<div class="color-step">{v:.1f}</div>' for v in step_values])

        return f"""
        <div id="colorBar" class="color-bar" style="background: linear-gradient(to right, {stops});"></div>
        <div id="colorSteps" class="color-steps">{steps_html}</div>
        """

    def wgs84_to_bd09(self, lon, lat):
        """WGS84坐标系转百度坐标系（BD09），支持标量和numpy数组"""
        lon = np.asarray(lon, dtype=np.float64)
        lat = np.asarray(lat, dtype=np.float64)

        # WGS84 -> GCJ02 (批量转换)
        self._init_transformer()
        gcj_lon, gcj_lat = self._transformer.transform(lon, lat)

        # GCJ02 -> BD09 (向量化计算)
        x_pi = np.pi * 3000.0 / 180.0
        z = np.sqrt(gcj_lon ** 2 + gcj_lat ** 2) + 0.00002 * np.sin(gcj_lat * x_pi)
        theta = np.arctan2(gcj_lat, gcj_lon) + 0.000003 * np.cos(gcj_lon * x_pi)
        bd_lon = z * np.cos(theta) + 0.0065
        bd_lat = z * np.sin(theta) + 0.006

        if bd_lon.ndim == 0:
            return float(bd_lon), float(bd_lat)
        return bd_lon, bd_lat

    def _init_transformer(self):
        """延迟初始化pyproj Transformer（只创建一次）"""
        if not hasattr(self, '_transformer'):
            self._transformer = Transformer.from_crs("EPSG:4326", "EPSG:4490", always_xy=True)

    def _calculate_sample_step(self, grid_shape, target_count=800):
        """自动计算采样步长，控制网格数量在合理范围内"""
        total_points = grid_shape[0] * grid_shape[1]
        if total_points <= target_count:
            return 1
        return max(1, int(np.sqrt(total_points / target_count)))

    def generate_grid_polygons(self, sample_step=None):
        """生成网格多边形数据（批量向量化坐标转换）"""
        if not self.current_data:
            return []

        lat, lon = self.current_data['lat'], self.current_data['lon']

        if sample_step is None:
            sample_step = self._calculate_sample_step(lat.shape)

        sampled_lats = lat[::sample_step, ::sample_step]
        sampled_lons = lon[::sample_step, ::sample_step]

        print(f"采样: {lat.shape} -> {sampled_lats.shape} (步长={sample_step})")

        rows, cols = sampled_lats.shape

        # 批量收集四个角点坐标 (每个网格4个角点)
        # 角点顺序: (i,j) (i,j+1) (i+1,j+1) (i+1,j)
        corners_lat = np.stack([
            sampled_lats[:-1, :-1], sampled_lats[:-1, 1:],
            sampled_lats[1:, 1:], sampled_lats[1:, :-1]
        ], axis=-1)  # shape: (rows-1, cols-1, 4)

        corners_lon = np.stack([
            sampled_lons[:-1, :-1], sampled_lons[:-1, 1:],
            sampled_lons[1:, 1:], sampled_lons[1:, :-1]
        ], axis=-1)  # shape: (rows-1, cols-1, 4)

        # 批量转换为百度坐标
        bd_lons, bd_lats = self.wgs84_to_bd09(corners_lon, corners_lat)
        # shape: (rows-1, cols-1, 4)

        # 构建多边形列表
        num_rows, num_cols = corners_lat.shape[0], corners_lat.shape[1]
        polygons = []

        for i in range(num_rows):
            for j in range(num_cols):
                # 中心点 (WGS84)
                center_lat = np.mean(corners_lat[i, j])
                center_lon = np.mean(corners_lon[i, j])

                polygons.append({
                    'points': [[float(bd_lons[i, j, k]), float(bd_lats[i, j, k])] for k in range(4)],
                    'center_lat': float(center_lat),
                    'center_lon': float(center_lon),
                    'grid_i': i,
                    'grid_j': j,
                    'original_i': i * sample_step,
                    'original_j': j * sample_step
                })

        print(f"生成 {len(polygons)} 个网格多边形")
        return polygons

    def generate_visualization(self, sample_step=None, output_dir='./outdata'):
        """生成完整的百度地图可视化HTML"""
        if not self.current_data or not self.current_data['variables']:
            print("无可用数据")
            return None

        if sample_step is None:
            sample_step = self._calculate_sample_step(self.current_data['lat'].shape)

        # 生成网格多边形
        grid_polygons = self.generate_grid_polygons(sample_step)
        if not grid_polygons:
            print("网格生成失败")
            return None

        # 预计算所有网格点的行列索引（用于向量化提取）
        row_indices = np.array([g['original_i'] for g in grid_polygons], dtype=np.intp)
        col_indices = np.array([g['original_j'] for g in grid_polygons], dtype=np.intp)

        # 为每个变量和时间步准备数据（向量化提取）
        var_time_data = {}
        for var_name, var_info in self.current_data['variables'].items():
            num_times = var_info['num_times']
            sampled_values = []

            for t in range(num_times):
                time_data = var_info['all_times_data'][t]
                # 向量化索引：一次性提取所有网格点的值
                safe_rows = np.clip(row_indices, 0, time_data.shape[0] - 1)
                safe_cols = np.clip(col_indices, 0, time_data.shape[1] - 1)
                values = time_data[safe_rows, safe_cols]
                values = np.where(np.isnan(values), 0.0, values)
                sampled_values.append(values.tolist())

            var_time_data[var_name] = {
                'all_times_values': sampled_values,
                'units': var_info['units'],
                'description': var_info['description'],
                'min': var_info['min'],
                'max': var_info['max'],
                'num_times': num_times,
                'color_scheme': var_info['color_scheme']
            }

        # 生成HTML
        html = self._generate_html(grid_polygons, var_time_data, sample_step)

        if not html:
            return None

        output_file = os.path.join(output_dir, f"wrf_grid_visualization_{len(self.current_data['time_info']['times'])}_times.html")
        with open(output_file, 'w', encoding='utf-8') as f:
            f.write(html)

        print(f"\n可视化文件已生成: {output_file}")
        print(
            f"网格数: {len(grid_polygons)}, 时间步: {len(self.current_data['time_info']['times'])}, 变量: {list(var_time_data.keys())}")

        return output_file

    def export_geojson(self, output_dir, sample_step=None):
        """将当前数据导出为 GeoJSON 格式（向量化）"""
        if not self.current_data or not self.current_data['variables']:
            print("无可用数据")
            return None

        lat, lon = self.current_data['lat'], self.current_data['lon']
        time_labels = self.current_data['time_info']['times']
        num_times = len(time_labels)

        if sample_step is None:
            sample_step = self._calculate_sample_step(lat.shape)

        # 采样网格
        sampled_lats = lat[::sample_step, ::sample_step]
        sampled_lons = lon[::sample_step, ::sample_step]
        rows, cols = sampled_lats.shape

        # 预生成行列索引
        grid_i, grid_j = np.meshgrid(
            np.arange(cols) * sample_step,
            np.arange(rows) * sample_step,
            indexing='ij'
        )

        # 检查是否有风分量用于计算衍生变量
        has_wind = 'U10' in self.current_data['variables'] and 'V10' in self.current_data['variables']

        output_files = []
        for t in range(num_times):
            timestamp = self.current_data['time_info']['timestamps'][t]
            features = []

            # 提取当前时间步所有变量的采样值
            var_sampled = {}
            for var_name, var_info in self.current_data['variables'].items():
                time_data = var_info['all_times_data'][t]
                var_sampled[var_name] = time_data[::sample_step, ::sample_step]

            # 计算衍生变量 (向量化)
            if has_wind:
                u10 = var_sampled['U10']
                v10 = var_sampled['V10']
                var_sampled['WSPEED'] = np.sqrt(u10 ** 2 + v10 ** 2)
                var_sampled['WDIR'] = np.degrees(np.arctan2(-u10, -v10)) % 360

            # 构建特征
            for i in range(rows):
                for j in range(cols):
                    if np.isnan(sampled_lats[i, j]) or np.isnan(sampled_lons[i, j]):
                        continue

                    props = {
                        'time': timestamp.isoformat(),
                        'grid_i': int(grid_i[i, j]),
                        'grid_j': int(grid_j[i, j]),
                        'latitude': float(sampled_lats[i, j]),
                        'longitude': float(sampled_lons[i, j]),
                    }
                    for var_name, vals in var_sampled.items():
                        val = vals[i, j]
                        props[var_name] = float(val) if not np.isnan(val) else None

                    features.append({
                        'type': 'Feature',
                        'geometry': {
                            'type': 'Point',
                            'coordinates': [float(sampled_lons[i, j]), float(sampled_lats[i, j])]
                        },
                        'properties': props
                    })

            geojson = {
                'type': 'FeatureCollection',
                'features': features
            }

            output_file = os.path.join(output_dir, f"wrf_{time_labels[t]}_t{t}.geojson")
            with open(output_file, 'w', encoding='utf-8') as f:
                json.dump(geojson, f, indent=2, ensure_ascii=False)
            output_files.append(output_file)
            print(f"  [{t + 1}/{num_times}] {output_file} ({len(features)} 个特征)")

        print(f"\n✅ GeoJSON 导出完成: {len(output_files)} 个文件 -> {output_dir}")
        return output_files

    def export_viz_data(self, output_dir, sample_step=None):
        """导出可视化数据为 JSON 文件（供 Flask 页面使用）"""
        if not self.current_data or not self.current_data['variables']:
            print("无可用数据")
            return None

        if sample_step is None:
            sample_step = self._calculate_sample_step(self.current_data['lat'].shape)

        # 生成网格多边形
        grid_polygons = self.generate_grid_polygons(sample_step)
        if not grid_polygons:
            print("网格生成失败")
            return None

        # 预计算索引
        row_indices = np.array([g['original_i'] for g in grid_polygons], dtype=np.intp)
        col_indices = np.array([g['original_j'] for g in grid_polygons], dtype=np.intp)

        # 准备变量数据（含所有时间步）
        var_time_data = {}
        for var_name, var_info in self.current_data['variables'].items():
            num_times = var_info['num_times']
            sampled_values = []
            for t in range(num_times):
                time_data = var_info['all_times_data'][t]
                safe_rows = np.clip(row_indices, 0, time_data.shape[0] - 1)
                safe_cols = np.clip(col_indices, 0, time_data.shape[1] - 1)
                values = time_data[safe_rows, safe_cols]
                values = np.round(np.where(np.isnan(values), 0.0, values), 2)
                sampled_values.append(values.tolist())

            var_time_data[var_name] = {
                'all_times_values': sampled_values,
                'units': var_info['units'],
                'description': var_info['description'],
                'min': round(float(var_info['min']), 2),
                'max': round(float(var_info['max']), 2),
                'num_times': num_times,
                'color_scheme': var_info['color_scheme']
            }

        # 计算中心点（百度坐标系）
        centers = [g['center_lon'] for g in grid_polygons]
        center_lon = float(np.mean(centers))
        center_lat = float(np.mean([g['center_lat'] for g in grid_polygons]))
        bd_center_lon, bd_center_lat = self.wgs84_to_bd09(center_lon, center_lat)

        # 清理多边形数据（确保 JSON 可序列化）
        clean_polygons = []
        for g in grid_polygons:
            clean_polygons.append({
                'points': g['points'],
                'center_lat': float(g['center_lat']),
                'center_lon': float(g['center_lon']),
                'grid_i': int(g['grid_i']),
                'grid_j': int(g['grid_j']),
            })

        # 保存 JSON 文件
        os.makedirs(output_dir, exist_ok=True)

        with open(os.path.join(output_dir, 'polygons.json'), 'w') as f:
            json.dump(clean_polygons, f)
        with open(os.path.join(output_dir, 'variables.json'), 'w') as f:
            json.dump(var_time_data, f)

        meta = {
            'center': [bd_center_lon, bd_center_lat],
            'default_var': list(var_time_data.keys())[0],
            'time_labels': self.current_data['time_info']['times'],
            'num_times': len(self.current_data['time_info']['times']),
            'sample_step': sample_step,
            'file_name': self.current_data['file_name'],
            'has_multiple_times': self.current_data['time_info']['num_times'] > 1,
        }
        with open(os.path.join(output_dir, 'meta.json'), 'w') as f:
            json.dump(meta, f, ensure_ascii=False)

        print(f"\n可视化数据已导出: {output_dir}")
        print(f"  网格数: {len(clean_polygons)}, 时间步: {meta['num_times']}, 变量: {list(var_time_data.keys())}")
        return output_dir

    def _generate_html(self, grid_polygons, var_time_data, sample_step):
        """生成完整的HTML页面"""
        time_labels = self.current_data['time_info']['times']
        num_times = len(time_labels)
        has_multiple_times = num_times > 1

        default_var = list(var_time_data.keys())[0]

        # 计算地图中心点
        centers = [g['center_lon'] for g in grid_polygons]
        center_lon, center_lat = np.mean(centers), np.mean([g['center_lat'] for g in grid_polygons])
        bd_center_lon, bd_center_lat = self.wgs84_to_bd09(center_lon, center_lat)

        html = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>WRF气象数据可视化 - {self.current_data['file_name']}</title>
    <style>
        #mapContainer {{ width: 100%; height: 700px; }}
        .info, .control-panel {{ padding: 10px; background: #f5f5f5; border-bottom: 1px solid #ccc; }}
        .control-panel {{ background: #e9e9e9; }}
        select, button {{ margin: 5px; padding: 5px 10px; }}
        button {{ background: #007bff; color: white; border: none; border-radius: 4px; cursor: pointer; }}
        button:hover {{ background: #0056b3; }}
        .legend {{
            position: absolute; top: 120px; right: 20px; padding: 15px; background: white;
            border-radius: 8px; box-shadow: 0 0 15px rgba(0,0,0,0.2); z-index: 1000; min-width: 250px;
        }}
        .color-bar {{ height: 25px; width: 100%; margin: 8px 0; border-radius: 4px; border: 1px solid #ddd; }}
        .color-steps {{ display: flex; justify-content: space-between; margin-top: 5px; font-size: 11px; }}
        .color-step {{ text-align: center; flex: 1; }}
        .time-info {{ background: #e7f3ff; padding: 8px; margin: 5px 0; border-radius: 4px; border-left: 4px solid #007bff; }}
    </style>
</head>
<body>
    <div class="info">
        <h3>WRF气象数据可视化 - 百度地图</h3>
        <p><strong>文件:</strong> {self.current_data['file_name']} | <strong>采样步长:</strong> {sample_step} | <strong>时间步:</strong> {num_times}</p>
    </div>
    <div class="control-panel">
        <select id="variableSelect" onchange="changeVariable()">
            {''.join([f'<option value="{v}">{v} ({var_time_data[v]["units"]})</option>' for v in var_time_data.keys()])}
        </select>
        {f'<select id="timeSelect" onchange="changeTime()">{"".join([f"<option value={i}>{time_labels[i]}</option>" for i in range(num_times)])}</select><button onclick="animateTime()">播放动画</button>' if has_multiple_times else ''}
        <button onclick="toggleDisplay()">切换显示</button>
        <button onclick="showStats()">统计信息</button>
        <button onclick="locateMap()">定位</button>
    </div>
    <div id="timeDisplay" class="time-info">{'当前时间: ' + time_labels[0] if has_multiple_times else '数据时间: ' + time_labels[0]}</div>
    <div id="mapContainer"></div>
    <div class="legend" id="legend">
        <div id="legendTitle"><strong>{default_var} ({var_time_data[default_var]['units']})</strong></div>
        {self.generate_color_gradient(default_var)}
        <div id="legendValues" style="text-align:center; margin-top:5px;">范围: {var_time_data[default_var]['min']:.2f} ~ {var_time_data[default_var]['max']:.2f}</div>
    </div>
    <script src="https://api.map.baidu.com/api?v=3.0&ak={self.api_key}"></script>
    <script>
        const gridData = {json.dumps(grid_polygons)};
        const varData = {json.dumps(var_time_data)};
        const timeLabels = {json.dumps(time_labels)};
        const colorSchemes = {json.dumps(self.color_schemes)};

        let currentVar = '{default_var}';
        let currentTime = 0;
        let overlays = [];
        let animInterval = null;

        const map = new BMap.Map("mapContainer");
        map.centerAndZoom(new BMap.Point({bd_center_lon}, {bd_center_lat}), 10);
        map.enableScrollWheelZoom(true);
        map.addControl(new BMap.NavigationControl());

        function getColor(value, variable) {{
            const info = varData[variable];
            if (!info) return '#808080';
            const minVal = info.min, maxVal = info.max;
            if (minVal === maxVal) return '#0000ff';
            const norm = Math.max(0, Math.min(1, (value - minVal) / (maxVal - minVal)));
            const scheme = colorSchemes[info.color_scheme];
            const colors = scheme.colors;
            const idx = norm * (colors.length - 1);
            const iLow = Math.floor(idx), iHigh = Math.ceil(idx);
            if (iLow === iHigh) return colors[iLow];
            const factor = idx - iLow;
            const c1 = colors[iLow], c2 = colors[iHigh];
            const r1=parseInt(c1.slice(1,3),16), g1=parseInt(c1.slice(3,5),16), b1=parseInt(c1.slice(5,7),16);
            const r2=parseInt(c2.slice(1,3),16), g2=parseInt(c2.slice(3,5),16), b2=parseInt(c2.slice(5,7),16);
            return `#${{Math.round(r1+(r2-r1)*factor).toString(16).padStart(2,'0')}}${{Math.round(g1+(g2-g1)*factor).toString(16).padStart(2,'0')}}${{Math.round(b1+(b2-b1)*factor).toString(16).padStart(2,'0')}}`;
        }}

        function updateLegend() {{
            const info = varData[currentVar];
            const scheme = colorSchemes[info.color_scheme];
            const stops = scheme.colors.map((c,i)=>`${{c}} ${{i/(scheme.colors.length-1)*100}}%`).join(',');
            document.getElementById('colorBar').style.background = `linear-gradient(to right, ${{stops}})`;
            document.getElementById('legendTitle').innerHTML = `<strong>${{currentVar}}</strong> (${{info.units}})`;
            document.getElementById('legendValues').innerHTML = `范围: ${{info.min.toFixed(2)}} ~ ${{info.max.toFixed(2)}}`;
            // 更新渐变色阶标签
            const stepsEl = document.getElementById('colorSteps');
            if (stepsEl) {{
                const minVal = info.min, maxVal = info.max;
                const n = stepsEl.children.length;
                for (let i = 0; i < n; i++) {{
                    stepsEl.children[i].textContent = (minVal + (maxVal - minVal) * i / (n - 1)).toFixed(1);
                }}
            }}
        }}

        function locateMap() {{
            const points = [];
            gridData.forEach(g => g.points.forEach(p => points.push(new BMap.Point(p[0], p[1]))));
            if (points.length) map.setViewport(points);
        }}

        function drawGrids() {{
            overlays.forEach(o => map.removeOverlay(o));
            overlays = [];
            const values = varData[currentVar].all_times_values[currentTime];
            if (!values) return;
            gridData.forEach((grid, idx) => {{
                const color = getColor(values[idx], currentVar);
                const points = grid.points.map(p => new BMap.Point(p[0], p[1]));
                const poly = new BMap.Polygon(points, {{
                    strokeColor: color, strokeWeight: 1, strokeOpacity: 0.8,
                    fillColor: color, fillOpacity: 0.6
                }});
                poly.addEventListener('click', () => {{
                    const infoWin = new BMap.InfoWindow(`
                        <div style="min-width:200px;">
                            <b>${{currentVar}}</b>: ${{values[idx].toFixed(2)}} ${{varData[currentVar].units}}<br>
                            <b>位置</b>: (${{grid.center_lat.toFixed(2)}}°N, ${{grid.center_lon.toFixed(2)}}°E)
                        </div>
                    `);
                    map.openInfoWindow(infoWin, poly.getBounds().getCenter());
                }});
                map.addOverlay(poly);
                overlays.push(poly);
            }});
        }}

        function toggleDisplay() {{
            if (overlays.length) {{
                overlays.forEach(o => map.removeOverlay(o));
                overlays = [];
            }} else drawGrids();
        }}

        function changeVariable() {{
            currentVar = document.getElementById('variableSelect').value;
            updateLegend();
            if (overlays.length) drawGrids();
        }}

        function changeTime() {{
            currentTime = parseInt(document.getElementById('timeSelect').value);
            document.getElementById('timeDisplay').innerHTML = `当前时间: ${{timeLabels[currentTime]}}`;
            if (overlays.length) drawGrids();
        }}

        function animateTime() {{
            if (animInterval) {{
                clearInterval(animInterval);
                animInterval = null;
                document.querySelector('button[onclick="animateTime()"]').textContent = '播放动画';
                return;
            }}
            document.querySelector('button[onclick="animateTime()"]').textContent = '停止动画';
            animInterval = setInterval(() => {{
                currentTime = (currentTime + 1) % varData[currentVar].num_times;
                if(document.getElementById('timeSelect')) document.getElementById('timeSelect').value = currentTime;
                document.getElementById('timeDisplay').innerHTML = `当前时间: ${{timeLabels[currentTime]}}`;
                if (overlays.length) drawGrids();
            }}, 1000);
        }}

        function showStats() {{
            const values = varData[currentVar].all_times_values[currentTime];
            const minV = Math.min(...values), maxV = Math.max(...values), avgV = values.reduce((a,b)=>a+b)/values.length;
            alert(`${{currentVar}} 统计\\n时间: ${{timeLabels[currentTime]}}\\n最小值: ${{minV.toFixed(2)}}\\n最大值: ${{maxV.toFixed(2)}}\\n平均值: ${{avgV.toFixed(2)}}\\n单位: ${{varData[currentVar].units}}`);
        }}

        drawGrids();
        updateLegend();
        setTimeout(locateMap, 500);
    </script>
</body>
</html>"""
        return html


def main():
    parser = argparse.ArgumentParser(description='WRF气象数据可视化工具')
    parser.add_argument('--input', '-i', default='./wrfoutdata',
                        help='WRF输出文件目录 (默认: ./wrfoutdata)')
    parser.add_argument('--output', '-o', default='./outdata',
                        help='输出目录 (默认: ./outdata)')
    parser.add_argument('--format', '-f', choices=['html', 'geojson'], default='html',
                        help='输出格式: html (百度地图可视化) 或 geojson (GeoJSON文件) (默认: html)')
    parser.add_argument('--stride', '-s', type=int, default=None,
                        help='GeoJSON模式下的采样步长 (默认: 自动计算)')
    parser.add_argument('--sample-step', '-S', type=int, default=None,
                        help='HTML模式下的网格采样步长 (默认: 自动计算)')
    parser.add_argument('--api-key', '-k', default=os.environ.get('BAIDU_MAP_AK', ''),
                        help='百度地图API Key (HTML模式, 默认: 环境变量 BAIDU_MAP_AK)')
    args = parser.parse_args()

    visualizer = WRFVisualizer(api_key=args.api_key)

    if not os.path.exists(args.input):
        print(f"错误: 输入目录不存在 - {args.input}")
        return

    os.makedirs(args.output, exist_ok=True)

    if not visualizer.process_multiple_files(args.input):
        print("处理失败")
        return

    if args.format == 'geojson':
        output = visualizer.export_geojson(args.output, sample_step=args.stride)
    else:
        output = visualizer.generate_visualization(sample_step=args.sample_step, output_dir=args.output)

    if output:
        print(f"\n✅ 完成")


if __name__ == "__main__":
    main()