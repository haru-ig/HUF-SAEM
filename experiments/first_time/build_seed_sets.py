"""Step 5: build the ordered seed sets for the HUF-SAEM arm and the control arm.

Both arms emit their seeds in manifest order (phase2.seed_order: manifest):

  HUF-SAEM : step-0 (500) -> breadth (1000) -> targeted seeds (517)
  control  : step-0 (500) -> breadth (1000) -> 517 extra plain programs

Plain programs are taken AS GENERATED, in generation order (0.fuzz, 1.fuzz,
...), including ones that do not compile and exact duplicates -- so the first
1500 inputs of both arms are exactly a plain Fuzz4All run's output.

Seeds are symlinked as <id>.cpp; nothing is copied or edited.

Defaults reproduce v1 (517 extras). --v2 uses the diverse-generation corpora
and experiments/first_time_v2; there the control-extra count is taken from the
number of accepted targeted seeds, so both arms get equally long seed lists.
--run-dir <final_experiment_k> does the same inside one final-experiment run folder.
"""

from __future__ import annotations

import json
import os
import sys

REPO = "/home/ec2-user/HUF-SAEM"
OUT = os.path.join(REPO, "experiments/first_time")
PLAIN = [
    ("step0", os.path.join(REPO, "outputs/step0_reference"), 500),
    ("breadth", os.path.join(REPO, "outputs/step5_breadth"), 1000),
]
EXTRA = ("ctlextra", os.path.join(REPO, "outputs/step5_control_extra"), 517)
TARGETED = os.path.join(OUT, "target_seeds")


def plain_rows(label: str, folder: str, n: int):
    rows = []
    for i in range(n):
        path = os.path.join(folder, f"{i}.fuzz")
        if not os.path.exists(path):
            sys.exit(f"missing {path}: generation not finished?")
        rows.append(({"src": f"{label}/{i}.fuzz", "id": f"{label}_{i:04d}", "accepted": True,
                      "class": "run", "bytes": os.path.getsize(path), "known_bug": []}, path))
    return rows


def targeted_rows():
    rows, seen = [], set()
    for line in open(os.path.join(TARGETED, "manifest.jsonl")):
        r = json.loads(line)
        if r.get("accepted"):
            # id = sha1 of the program text: two targets can yield the identical
            # program; keep the first, it is one seed (seen in final run 3)
            if r["id"] in seen:
                print(f"  duplicate targeted seed {r['id']} ({r['src']}), skipped")
                continue
            seen.add(r["id"])
            rows.append((r, os.path.join(TARGETED, "seeds", f"{r['id']}.cpp")))
    return rows


def write_set(name: str, rows) -> None:
    d = os.path.join(OUT, name)
    os.makedirs(os.path.join(d, "seeds"), exist_ok=True)
    ids = set()
    with open(os.path.join(d, "manifest.jsonl"), "w") as f:
        for r, src in rows:
            assert r["id"] not in ids, r["id"]
            ids.add(r["id"])
            link = os.path.join(d, "seeds", f"{r['id']}.cpp")
            if os.path.lexists(link):
                os.remove(link)
            os.symlink(os.path.abspath(src), link)
            f.write(json.dumps(r) + "\n")
    print(f"{name}: {len(rows)} seeds -> {d}")


V2_OUT = os.path.join(REPO, "experiments/first_time_v2")
V2_PLAIN = [
    ("step0", os.path.join(REPO, "outputs/step0_diverse"), 500),
    ("breadth", os.path.join(REPO, "outputs/step5_breadth_diverse"), 1000),
]
V2_EXTRA = ("ctlextra", os.path.join(REPO, "outputs/step5_control_extra_diverse"))


def main() -> None:
    global OUT, TARGETED
    plain_spec, extra = PLAIN, EXTRA
    if "--run-dir" in sys.argv[1:]:
        # final experiment: everything inside one run folder (final_experiment_<k>)
        run = os.path.abspath(sys.argv[sys.argv.index("--run-dir") + 1])
        OUT, TARGETED = os.path.join(run, "seed_sets"), os.path.join(run, "steps1_4", "target_seeds")
        plain = [row for label, folder, n in [("step0", os.path.join(run, "step0_breadth", "step0"), 500),
                                              ("breadth", os.path.join(run, "step0_breadth", "breadth"), 1000)]
                 for row in plain_rows(label, folder, n)]
        targeted = targeted_rows()
        os.makedirs(OUT, exist_ok=True)
        write_set("seeds_hufsaem", plain + targeted)
        write_set("seeds_control", plain + plain_rows("ctlextra", os.path.join(run, "control_extras", "corpus"),
                                                      len(targeted)))
        return
    if "--v2" in sys.argv[1:]:
        OUT, TARGETED = V2_OUT, os.path.join(V2_OUT, "target_seeds")
        plain_spec = V2_PLAIN
    plain = [row for label, folder, n in plain_spec for row in plain_rows(label, folder, n)]
    targeted = targeted_rows()
    if "--v2" in sys.argv[1:]:
        extra = V2_EXTRA + (len(targeted),)
    write_set("seeds_hufsaem", plain + targeted)
    write_set("seeds_control", plain + plain_rows(*extra))


if __name__ == "__main__":
    main()
