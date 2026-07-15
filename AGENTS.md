# Repository Guidelines

## Project Structure & Module Organization
This repository is a Python/Flask WRF weather visualization system. `app.py` contains the Flask service, embedded web UI, task orchestration, domain validation, and HPC session handling. `wrfautosystemmap.py` processes WRF output files and exports visualization data. `domain_utils.py` contains WRF nesting and domain constraint helpers. `wrf.sh` automates WRF runs on the HPC environment. Jinja templates live in `templates/`, tests live in `tests/`, generated visualization JSON is stored under `outdata/viz/`, and raw WRF output is expected in `wrfoutdata/`.

## Build, Test, and Development Commands
Install runtime and test dependencies manually:
`pip install flask pexpect netCDF4 numpy pyproj pytest`

Run the local web app:
`python app.py`

Use a custom port:
`PORT=8888 python app.py`

Skip startup visualization generation:
`WRF_SKIP_AUTO_VIZ=1 python app.py`

Generate visualization output from local WRF files:
`python wrfautosystemmap.py -i ./wrfoutdata -o ./outdata`

Run all tests:
`python -m pytest -v`

## Coding Style & Naming Conventions
Use Python 3 with 4-space indentation and descriptive `snake_case` names for functions, variables, and test helpers. Keep constants in `UPPER_CASE`. Follow the existing style: focused helper functions for validation and data conversion, direct Flask route handlers in `app.py`, and clear Chinese user-facing messages where the UI already uses Chinese. Avoid committing generated caches such as `__pycache__/` or `.pytest_cache/`.

## Testing Guidelines
Tests use `pytest`. Add tests under `tests/` with filenames matching `test_*.py` and test functions named `test_*`. Cover Flask routes with `app.test_client()`, WRF visualization exports with temporary directories, and shell-script behavior with text assertions where appropriate. Run `python -m pytest -v` before submitting changes.

## Commit & Pull Request Guidelines
Recent commits use short, direct Chinese summaries, for example `结构的调整` or `conda环境更改`. Keep commit messages concise and focused on one change. Pull requests should describe the user-visible behavior, list test commands run, mention changes to generated data or HPC behavior, and include screenshots when UI or map rendering changes.
