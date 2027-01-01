"""diskport, WizTree 4.34 and WinDirStat 2.9.3 on the same generated tree, taking turns (the order rotates every
round). None runs as administrator. diskport: a fresh Python process (start-up included); WizTree: its CSV export
from start to exit; WinDirStat: from declining its elevation question to the title dropping "Scanning"
(wds_probe.timed), its window's own start-up left out.

Every run waits PAUSE seconds first (default 3): a scan that starts the moment another ends can take twice as
long while Windows still holds the folders just read, and WinDirStat's own window start-up always gave it
that gap, so without the pause the race favoured it.

    python benchmarks/space/race.py TREE WIZTREE64.EXE WINDIRSTAT.EXE [ROUNDS] [PAUSE]
"""

import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vs_wiztree
import wds_probe


def main(argv=None):
    args = argv or sys.argv[1:]
    root, wiz, wds = (os.path.abspath(a) for a in args[:3])
    rounds = int(args[3]) if len(args) > 3 else 5
    pause = float(args[4]) if len(args) > 4 else 3.0
    csv_path = os.path.join(tempfile.gettempdir(), "lp-race.csv")
    times = {"diskport": [], "diskport scan": [], "WizTree": [], "WinDirStat": [], "WinDirStat scanning": []}
    runners = ["diskport", "WizTree", "WinDirStat"]
    for i in range(rounds):
        order = runners[i % 3:] + runners[:i % 3]
        for who in order:
            time.sleep(pause)
            if who == "diskport":
                wall, scan, _files = vs_wiztree.run_diskport(root)
                times[who].append(wall)
                times["diskport scan"].append(scan)
            elif who == "WizTree":
                times[who].append(vs_wiztree.run_wiztree(wiz, root, csv_path))
            else:
                total, scanning = wds_probe.timed(wds, root)
                times[who].append(total)
                times["WinDirStat scanning"].append(scanning)
        print(f"round {i + 1} ({', '.join(order)}): " +
              ", ".join(f"{k} {v[-1]:.3f} s" for k, v in times.items()), flush=True)
    if os.path.exists(csv_path):
        os.remove(csv_path)
    print(json.dumps({k: round(statistics.median(v), 3) for k, v in times.items()}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
