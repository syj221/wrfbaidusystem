from pathlib import Path


def test_wrf_script_computes_grid_ratio_for_dynamic_domains():
    script = Path("wrf.sh").read_text()
    wps_step = script.split("step3_wps_processing() {", 1)[1].split("step4_wrf_running() {", 1)[0]
    wrf_step = script.split("step4_wrf_running() {", 1)[1]

    assert "WPS_GRID_RATIOS=$(csv_grid_ratios)" in wps_step
    assert "WRF_GRID_RATIOS=$(csv_grid_ratios)" in wrf_step
    assert "parent_grid_ratio    = ${WPS_GRID_RATIOS}" in wps_step
    assert "parent_time_step_ratio              = ${WRF_GRID_RATIOS}" in wrf_step


def test_wrf_script_uses_global_gfs_cache_instead_of_region_filter():
    script = Path("wrf.sh").read_text()
    gfs_step = script.split("step1_gfs_data_preparation() {", 1)[1].split("step2_environment_setup() {", 1)[0]

    assert "https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod" in gfs_step
    assert "https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/v16.3" in gfs_step
    assert "--spider" in gfs_step
    assert "wget -c --tries=3 --timeout=60 --read-timeout=300" in gfs_step
    assert "filter_gfs_0p25.pl" not in gfs_step
    assert 'local gfs_dir="${gfs_root}/${gfs_date}${gfs_hour}"' in gfs_step


def test_wrf_script_loads_task_config_and_writes_stage_status():
    script = Path("wrf.sh").read_text()

    assert "load_task_config()" in script
    assert "WRF_TASK_CONFIG" in script
    assert "write_stage()" in script
    assert "stage_status_${TASK_TAG}.jsonl" in script
    assert 'write_stage "wps" "running"' in script
    assert 'write_stage "wrf" "done"' in script


def test_wrf_script_uses_per_domain_parent_starts_and_task_logs():
    script = Path("wrf.sh").read_text()

    assert "WRF_I_PARENT_START_D$(printf" in script
    assert 'emit(f"WRF_I_PARENT_START_{suffix}", domain.get("i_parent_start"))' in script
    assert 'emit(f"WRF_J_PARENT_START_{suffix}", domain.get("j_parent_start"))' in script
    assert 'wrf_run_${TASK_TAG}.log' in script
    assert 'stage_status_${TASK_TAG}.jsonl' in script


def test_wrf_script_formats_leading_zero_dates_as_decimal():
    script = Path("wrf.sh").read_text()

    assert 'fmt2() { printf "%02d" "$((10#$1))"; }' in script
    assert 'START_DAY=$(fmt2 "$START_DAY")' in script
    assert 'END_MONTH=$(fmt2 "$END_MONTH")' in script
    assert 'gfs_hour=$(fmt2 "$gfs_hour")' in script
