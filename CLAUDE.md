# CLAUDE.md

Gesture access control on a PYNQ-Z2. Fingers shown to the camera select a lock and enter a 4-digit code. Simulated locks are controlled over MQTT. Feedback comes from the OLED and buzzer. See `README.md` for the full design and topic table.

## Workflow

- Edit the notebook through `uv run jupyter lab`. Jupytext keeps `.ipynb` and `.py` in sync.
- Commit only the `.py` files, never `.ipynb`.
- Code must also run on the PYNQ-Z2's older Python. Avoid new syntax and packages that won't install on the board.
- Keep the central notebook in the root. Logs go in `data/`, helper scripts in `scripts/`, the course guide and report figures in `docs/`. The report is `docs/REPORT.md`.

## Commenting style

- Add a docstring or comment only to methods longer than 1 or 2 lines.
- Use a one-line comment only where a section isn't obvious from the code.
- Keep comments short, plain and abbreviated. Example: `# debounce: digit must hold ~1s`.
- Don't use dashes (` - `, ` — `) or semicolons to chain ideas in comments.

## Requirements checklist

Every feature should clearly serve one of these. Check new work against them.

- **a) Sensors/actuators:** use at least two analogue or digital devices (covered by the OLED and buzzer).
- **b) Switches:** SW0 = admin mode, SW1 = lockdown of all locks.
- **c) Libraries:** OpenCV is mandatory and drives the gesture recognition. numpy, matplotlib and paho-mqtt are also used.
- **d) Central notebook:** everything ends up in one notebook that runs top to bottom without errors.
- **e) Data and modelling:** log every event (time, lock, result, brightness, latency) so it can be analysed, plotted and modelled.
- **f) Remote via MQTT:** locks and the controller only talk through the broker, using the topics in `README.md`.
- **Documentation:** each part should be explainable in the report (objective, method, results, critical analysis).
- **Demo:** each feature must be demonstrable live and in the backup video.

## Grading focus

Notebook 50%, report 25%, defence 25%. Aim for broad objectives, in-depth critical analysis and error-free execution.
