import pytest

import app as wrf_app


def _valid_submit_payload():
    return {
        "start_year": 2025,
        "start_month": 4,
        "start_day": 1,
        "start_hour": 0,
        "end_year": 2025,
        "end_month": 4,
        "end_day": 2,
        "end_hour": 0,
        "ref_lat": 32.048,
        "ref_lon": 118.825,
        "max_dom": 2,
        "dx_d01": 27000,
        "dy_d01": 27000,
        "e_we_d01": 100,
        "e_sn_d01": 80,
        "dx_d02": 9000,
        "dy_d02": 9000,
        "e_we_d02": 79,
        "e_sn_d02": 61,
        "i_parent_start_d02": 11,
        "j_parent_start_d02": 11,
    }


def test_index_uses_leaflet_instead_of_baidu_map():
    client = wrf_app.app.test_client()

    response = client.get("/")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "leaflet" in html.lower()
    assert "正在进行" in html
    assert "BMap" not in html
    assert "api.map.baidu.com" not in html


def test_config_page_contains_config_form_and_pick_map():
    client = wrf_app.app.test_client()

    response = client.get("/config")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "新建模拟任务" in html
    assert "pickMap" in html
    assert 'body class="config-page"' in html
    init_script = html.split("window.addEventListener('DOMContentLoaded'")[-1]
    assert "openConfigPanel();" in init_script
    assert "initExpertPanel();" in html
    assert "initDefaultDates();" in html
    assert "endHour" in html
    assert "loadRunningTasks();" not in init_script


def test_viz_data_invalid_id_returns_json_error():
    client = wrf_app.app.test_client()

    response = client.get("/api/viz-data/%3Cbad%3E/meta")

    assert response.status_code == 400
    assert response.content_type.startswith("application/json")
    assert "error" in response.get_json()


def test_task_display_id_contains_source_time_and_domains():
    payload = _valid_submit_payload()
    payload["data_source"] = "gfs"

    display_id = wrf_app.task_display_id(payload)

    assert display_id.startswith("gfs_2025040100-2025040200")
    assert "dom2" in display_id
    assert "d01-27km_d02-9km" in display_id


def test_build_task_config_contains_runtime_inputs():
    payload = _valid_submit_payload()
    payload["data_source"] = "gfs"
    payload["mp_physics"] = 8
    payload["cu_physics"] = 0

    config = wrf_app.build_task_config("task123", payload)

    assert config["task_id"] == "task123"
    assert config["data_source"] == "gfs"
    assert config["time_range"]["start_year"] == 2025
    assert config["center"] == {"lat": 32.048, "lon": 118.825}
    assert config["domains"][1]["id"] == "d02"
    assert config["domains"][1]["dx"] == 9000
    assert config["domains"][1]["i_parent_start"] == 11
    assert config["domains"][1]["j_parent_start"] == 11
    assert config["domains"][1]["parent_id"] == 1
    assert config["domains"][1]["parent_grid_ratio"] == 3
    assert config["physics"]["mp_physics"] == 8
    assert config["gfs_cache"]["mode"] == "global_cycle_fhour"


def test_hpc_upload_uses_base64_by_default():
    source = wrf_app.Path(wrf_app.__file__).read_text(encoding="utf-8")

    assert "def _send_scp" in source
    put_file = source.split("def put_file", 1)[1].split("def put_text_as_file", 1)[0]
    send_base64 = source.split("def _send_base64", 1)[1].split("def _wait_prompt", 1)[0]
    assert "_send_scp(local_path, remote_path, fname)" not in put_file
    assert "_send_base64" in put_file
    assert "上传方式: base64" in put_file
    assert "hashlib.sha256(data).hexdigest()" in put_file
    assert "remote_tmp" in send_base64
    assert "base64 -d" in send_base64
    assert "mv {q_tmp} {q_remote}" in send_base64
    assert "_verify_remote_file(remote_tmp" in send_base64


def test_viz_data_can_read_domain_specific_json(tmp_path, monkeypatch):
    client = wrf_app.app.test_client()
    out = tmp_path / "outdata"
    viz = out / "viz" / "multi_domain"
    d02 = viz / "d02"
    d02.mkdir(parents=True)
    (viz / "meta.json").write_text('{"available_domains":["d01","d02"],"default_domain":"d02"}', encoding="utf-8")
    (viz / "polygons.json").write_text('[{"root":true}]', encoding="utf-8")
    (d02 / "polygons.json").write_text('[{"domain":"d02"}]', encoding="utf-8")
    monkeypatch.setattr(wrf_app, "OUTPUT_DIR", out)

    response = client.get("/api/viz-data/multi_domain/polygons?domain=d02")

    assert response.status_code == 200
    assert response.get_json() == [{"domain": "d02"}]


def test_submit_internal_error_returns_json(monkeypatch):
    client = wrf_app.app.test_client()
    payload = _valid_submit_payload()

    def fail_local_coverage(_params):
        raise RuntimeError("forced failure")

    monkeypatch.setattr(wrf_app, "local_wrfout_covers", fail_local_coverage)

    response = client.post("/submit", json=payload)

    assert response.status_code == 500
    assert response.content_type.startswith("application/json")
    assert "forced failure" in response.get_json()["error"]


def test_submit_rejects_null_physics_value():
    client = wrf_app.app.test_client()
    payload = _valid_submit_payload()
    payload["mp_physics"] = None

    response = client.post("/submit", json=payload)

    assert response.status_code == 400
    assert "mp_physics" in response.get_json()["error"]


def test_task_page_existing_and_missing_task():
    client = wrf_app.app.test_client()
    task_id = "testtask123"
    wrf_app.tasks[task_id] = {
        "status": "pending",
        "params": _valid_submit_payload(),
        "current_step": 0,
        "needs_password": False,
        "log": "",
        "logs": [],
        "viz_url": "",
        "error": None,
    }
    try:
        response = client.get(f"/task/{task_id}")
        missing = client.get("/task/notfound123")
    finally:
        wrf_app.tasks.pop(task_id, None)

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "WRF 任务跟踪" in html
    assert "finalModal" in html
    assert 'class="flow-steps" id="steps"' in html
    assert "任务流程" in html
    assert 'href="/config">返回配置页面</a>' in html
    assert 'href="/">返回首页</a>' in html
    assert "alert('任务已完成" not in html
    assert missing.status_code == 404


def test_hpc_start_script_uses_task_specific_run_log():
    source = wrf_app.Path(wrf_app.__file__).read_text(encoding="utf-8")
    hpc_block = source.split("start_script = (", 1)[1].split("script_path =", 1)[0]
    remote_logs_block = source.split("remote_log_paths = [", 1)[1].split("]", 1)[0]

    assert "wrf_run_{tag}.log" in hpc_block
    assert "tee wrf_run.log" not in hpc_block
    assert "wrf_run_{tag}.log" in remote_logs_block
    assert "wrf_run.log" not in remote_logs_block


def test_remote_shell_script_syntax_failure_logs_context():
    class FakeHpc:
        def execute(self, command, **_kwargs):
            if command.startswith("bash -n"):
                return {
                    "returncode": 2,
                    "stdout": "wrf.sh: line 1310: unexpected EOF while looking for matching `\"'",
                }
            if command.startswith("nl -ba"):
                return {"returncode": 0, "stdout": "  1310\tmain \"$@\""}
            return {"returncode": 0, "stdout": ""}

    task = {}

    with pytest.raises(RuntimeError, match="wrf.sh 语法校验失败"):
        wrf_app._verify_remote_shell_script(FakeHpc(), task, "~/WRFwork/wrf.sh", "wrf.sh")

    texts = [item["text"] for item in task["logs"]]
    assert any("语法校验失败" in text for text in texts)
    assert any("unexpected EOF" in text for text in texts)
    assert any("main \"$@\"" in text for text in texts)


def test_hpc_submission_verifies_scripts_before_nohup():
    source = wrf_app.Path(wrf_app.__file__).read_text(encoding="utf-8")
    submit_block = source.split("# 上传 wrf.sh", 1)[1].split("# 轮询等待完成", 1)[0]

    assert "_verify_remote_shell_script(hpc, task, f\"{HPC_REMOTE_DIR}/wrf.sh\", \"wrf.sh\")" in submit_block
    assert "_verify_remote_shell_script(hpc, task, script_path" in submit_block
    assert submit_block.index("_verify_remote_shell_script(hpc, task, script_path") < submit_block.index("start_cmd =")


def test_hpc_polling_counts_all_domains():
    source = wrf_app.Path(wrf_app.__file__).read_text(encoding="utf-8")
    polling_block = source.split("domain_ids = [", 1)[1].split("download_cmd =", 1)[0]

    assert "for dom in domain_ids" in polling_block
    assert "wrfout_{dom}_*" in polling_block
    assert "all(counts.get(dom, 0) >= expected_count for dom in domain_ids)" in polling_block
    assert "wrfout_{target_domain}_*" not in polling_block


def test_api_tasks_only_returns_unfinished_without_password():
    client = wrf_app.app.test_client()
    wrf_app.tasks.clear()
    wrf_app.tasks.update({
        "running123": {
            "status": "running",
            "params": _valid_submit_payload(),
            "current_step": 2,
            "needs_password": True,
            "password": "secret",
            "log": "等待密码",
        },
        "done123": {
            "status": "done",
            "params": _valid_submit_payload(),
            "current_step": 7,
            "needs_password": False,
        },
    })
    try:
        response = client.get("/api/tasks")
        data = response.get_json()
    finally:
        wrf_app.tasks.clear()

    assert response.status_code == 200
    assert [item["id"] for item in data] == ["running123"]
    assert data[0]["status"] == "password"
    assert "password" not in data[0]
    assert "password" not in data[0]["params"]


def test_delete_history_deletes_regular_viz_dir_and_rejects_invalid(tmp_path, monkeypatch):
    client = wrf_app.app.test_client()
    out = tmp_path / "outdata"
    viz_dir = out / "viz" / "valid_20250101"
    viz_dir.mkdir(parents=True)
    (viz_dir / "meta.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(wrf_app, "OUTPUT_DIR", out)

    bad_response = client.delete("/api/history/../outside")
    delete_response = client.delete("/api/history/valid_20250101")

    assert bad_response.status_code == 400
    assert delete_response.status_code == 200
    assert not viz_dir.exists()


def test_delete_history_rejects_default_symlink(tmp_path, monkeypatch):
    client = wrf_app.app.test_client()
    out = tmp_path / "outdata"
    real_dir = out / "viz" / "real"
    real_dir.mkdir(parents=True)
    default_link = out / "viz" / "default"
    default_link.symlink_to(real_dir, target_is_directory=True)
    monkeypatch.setattr(wrf_app, "OUTPUT_DIR", out)

    response = client.delete("/api/history/default")

    assert response.status_code == 400
    assert default_link.exists()


def test_submit_rejects_too_many_domains():
    client = wrf_app.app.test_client()
    payload = _valid_submit_payload()
    payload["max_dom"] = 5

    response = client.post("/submit", json=payload)

    assert response.status_code == 400
    assert "必须在 1-4 之间" in response.get_json()["error"]


def test_submit_rejects_zero_child_resolution():
    client = wrf_app.app.test_client()
    payload = _valid_submit_payload()
    payload["dx_d02"] = 0

    response = client.post("/submit", json=payload)

    assert response.status_code == 400
    assert "dx_d02" in response.get_json()["error"]


def test_submit_rejects_inconsistent_dx_dy_ratio():
    client = wrf_app.app.test_client()
    payload = _valid_submit_payload()
    payload["dy_d02"] = 3000

    response = client.post("/submit", json=payload)

    assert response.status_code == 400
    assert "dx/dy 嵌套比" in response.get_json()["error"]


def test_submit_rejects_unsupported_grid_ratio():
    client = wrf_app.app.test_client()
    payload = _valid_submit_payload()
    payload["dx_d02"] = 3000
    payload["dy_d02"] = 3000

    response = client.post("/submit", json=payload)

    assert response.status_code == 400
    assert "嵌套比" in response.get_json()["error"]


def test_submit_rejects_child_domain_outside_parent():
    client = wrf_app.app.test_client()
    payload = _valid_submit_payload()
    payload["i_parent_start_d02"] = 90

    response = client.post("/submit", json=payload)

    assert response.status_code == 400
    assert "不能超出 D01" in response.get_json()["error"]


def test_build_task_config_keeps_parent_start_per_domain():
    payload = _valid_submit_payload()
    payload.update({
        "max_dom": 3,
        "dx_d03": 3000,
        "dy_d03": 3000,
        "e_we_d03": 40,
        "e_sn_d03": 31,
        "i_parent_start_d03": 7,
        "j_parent_start_d03": 8,
        "grid_ratio_d02": 3,
        "grid_ratio_d03": 3,
    })

    config = wrf_app.build_task_config("task456", payload)

    assert config["domains"][1]["i_parent_start"] == 11
    assert config["domains"][1]["j_parent_start"] == 11
    assert config["domains"][2]["i_parent_start"] == 7
    assert config["domains"][2]["j_parent_start"] == 8
    assert config["domains"][2]["parent_id"] == 2


def test_submit_normalizes_child_grid_counts(monkeypatch):
    client = wrf_app.app.test_client()
    payload = _valid_submit_payload()
    payload["e_sn_d02"] = 62
    captured = {}

    monkeypatch.setattr(wrf_app, "run_task", lambda task_id, params: captured.update(params=params))
    monkeypatch.setattr(wrf_app, "find_existing_viz", lambda *args, **kwargs: False)
    monkeypatch.setattr(wrf_app, "local_wrfout_covers", lambda _params: (False, ""))
    monkeypatch.setattr(wrf_app, "find_viz_for_params", lambda _params: False)
    monkeypatch.setattr(wrf_app, "find_local_coverage", lambda _params: (None, None))

    response = client.post("/submit", json=payload)

    assert response.status_code == 200
    assert captured["params"]["e_sn_d02"] == 61
    assert (captured["params"]["e_sn_d02"] - 1) % captured["params"]["grid_ratio_d02"] == 0


def test_submit_rejects_child_domain_outside_parent_after_normalization():
    client = wrf_app.app.test_client()
    payload = _valid_submit_payload()
    payload["i_parent_start_d02"] = 75
    payload["e_we_d02"] = 79

    response = client.post("/submit", json=payload)

    assert response.status_code == 400
    assert "不能超出 D01" in response.get_json()["error"]
