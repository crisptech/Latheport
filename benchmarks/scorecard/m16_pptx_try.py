"""M16 16o: write every deck of the tuning sets as .pptx with officeport and run the package checker (scratch use)."""
import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT.parent / "officeport" / "src"))
import officeport
from officeport import pptxwrite

SETS = {"pptx": ("work/office-corpus/pptx", "deck.pptx"), "ppt": ("work/m16/binkinds/ppt-tune", "deck.ppt"),
        "odp": ("work/m16/slidekinds/tune", "deck.odp"), "odg": ("work/m16/odgkinds/tune", "deck.odg"),
        "vsdx": ("work/office-corpus/vsdx", "deck.vsdx")}
out = Path(sys.argv[1])
which = sys.argv[2:] or list(SETS)
lost, probs = Counter(), Counter()
for kind in which:
    folder, src = SETS[kind]
    corpus = ROOT / folder
    man = json.loads((corpus / "manifest.json").read_text(encoding="utf-8"))
    names = [m["folder"].split("/")[-1] for m in man if not m.get("dropped")]
    good = n = 0
    for name in names:
        f = corpus / name / src
        if not f.exists():
            cand = [p for p in (corpus / name).iterdir() if p.suffix.lower() == "." + kind]
            if not cand:
                continue
            f = cand[0]
        n += 1
        dst = out / kind / f"{name}.pptx"
        dst.parent.mkdir(parents=True, exist_ok=True)
        t = time.perf_counter()
        try:
            rep = officeport.write_slides(f, dst)
        except Exception as e:  # noqa: BLE001
            print(kind, name, "ERROR", type(e).__name__, e)
            continue
        bad = pptxwrite.check(dst)
        good += not bad
        for b in bad:
            probs[b.split(":")[-1].strip()[:70]] += 1
        lost.update(rep["not_written"])
        if bad:
            print(kind, name, len(bad), bad[:3])
    print(f"== {kind}: {good} of {n} pass the checker")
print("problems:", probs.most_common(30))
print("not written:", lost.most_common(40))
