import json

import numpy as np

from wrfbaidumap import WRFVisualizer


def test_export_viz_data_writes_wgs84_coordinates(tmp_path):
    visualizer = WRFVisualizer()
    visualizer.current_data = {
        "file_name": "unit_test",
        "lat": np.array([[32.0, 32.0], [32.1, 32.1]]),
        "lon": np.array([[118.0, 118.1], [118.0, 118.1]]),
        "time_info": {
            "times": ["2025-04-01_00:00:00"],
            "num_times": 1,
        },
        "variables": {
            "temperature": {
                "all_times_data": [np.array([[291.0, 292.0], [293.0, 294.0]])],
                "units": "K",
                "description": "temperature",
                "min": 291.0,
                "max": 294.0,
                "num_times": 1,
                "color_scheme": "temperature",
            }
        },
    }

    visualizer.export_viz_data(str(tmp_path), sample_step=1)

    polygons = json.loads((tmp_path / "polygons.json").read_text())
    meta = json.loads((tmp_path / "meta.json").read_text())

    assert meta["coordinate_system"] == "wgs84"
    assert meta["center"] == [118.05, 32.05]
    assert polygons[0]["points"] == [
        [118.0, 32.0],
        [118.1, 32.0],
        [118.1, 32.1],
        [118.0, 32.1],
    ]
