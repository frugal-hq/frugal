import sys
from pathlib import Path
from run import TASKS, score_workspace

for ws in sorted(p for p in Path(sys.argv[1]).iterdir() if p.is_dir()):
    parts = ws.name.split("__")
    if len(parts) != 4 or not parts[0].startswith("big-") or parts[0] not in TASKS: continue
    tid, arm, model, r = parts
    s = score_workspace(tid, arm, model, ws)
    print(f"{tid} {arm} run{r} correct={s['correct']} {s['reason']}")
