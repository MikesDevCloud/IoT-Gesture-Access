"""Evaluate the finger counter of the central notebook on the labelled photos from pin_lock.

Writes data/recognition.csv with one row per photo and condition. The photos are real. The changes
in light are simulated by scaling all channels (brightness) or only red (light colour).

Usage: uv run python scripts/evaluate_counter.py
"""
import csv
import glob
import os
import re

import cv2
import numpy as np

os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))  # run from the repo root

OUT = "data/recognition.csv"
CUTOFFS = range(140, 221, 5)
BRIGHTNESS = [0.25, 0.35, 0.5, 0.6, 0.7, 0.85, 1, 1.25, 1.5, 2]
RED = [0.5, 0.6, 0.7, 0.8, 0.9, 1, 1.1, 1.2, 1.35, 1.5]
RANDOM_LIGHTS = 20  # random light conditions per photo, for the model
NOISE = 3  # sensor noise added after scaling, std. dev. in grey levels


def load_counter():
    """ Run only the gesture recognition cell of the notebook. """
    with open("Notebook_Gesture_Access_Control_Vidal_Heras.py") as f:
        src = f.read()
    ns = {"cv2": cv2, "np": np}
    exec(src[src.index("# ## Gesture recognition"):src.index("# ## Camera\n")], ns)
    return ns


def redness_cr(box):
    """ The first version of the skin mask, kept for the comparison. """
    return cv2.cvtColor(cv2.GaussianBlur(box, (7, 7), 0), cv2.COLOR_BGR2YCrCb)[:, :, 1]


def change_light(box, brightness, red, rng):
    if brightness == 1 and red == 1:
        return box
    scaled = box * np.array([brightness, brightness, brightness * red]) + rng.normal(0, NOISE, box.shape)
    return np.clip(scaled, 0, 255).astype(np.uint8)


def main():
    rng = np.random.default_rng(7)
    counter = load_counter()

    def count(red, cutoff):
        """ Return (fingers, palm radius). fingers is -1 without a hand. """
        palm = counter["find_palm"](counter["skin_mask"](red, cutoff))
        if palm is None:
            return -1, 0
        return len(counter["find_fingers"](*palm[1:])), palm[3]

    photos = []
    for path in sorted(glob.glob("data/captures/**/*_box.png", recursive=True)):
        found = re.search(r"true(\d)_pred(\w+)_cut(\d+)_(\d+)_box", path)
        if found:  # skips photos of the first mask version
            photos.append((found[4], int(found[1]), int(found[3]), cv2.imread(path)))

    with open(OUT, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["experiment", "photo", "fingers", "palm", "cutoff", "brightness", "red", "predicted"])

        sizes = {}
        for name, fingers, cutoff, box in photos:
            predicted, palm = count(counter["redness"](box), cutoff)
            sizes[name] = round(palm / box.shape[1], 3)  # palm radius as a share of the box width
            writer.writerow(["photo", name, fingers, sizes[name], cutoff, 1, 1, predicted])
            for method, redness in (("cutoff_rg", counter["redness"](box)), ("cutoff_cr", redness_cr(box))):
                for c in CUTOFFS:
                    writer.writerow([method, name, fingers, sizes[name], c, 1, 1, count(redness, c)[0]])

        conditions = [("brightness", b, 1) for b in BRIGHTNESS] + [("red", 1, r) for r in RED]
        for experiment, brightness, red in conditions:
            changed = [counter["redness"](change_light(p[3], brightness, red, rng)) for p in photos]
            by_cutoff = {c: [count(x, c)[0] for x in changed] for c in CUTOFFS}
            best = max(CUTOFFS, key=lambda c: sum(n == p[1] for n, p in zip(by_cutoff[c], photos)))
            for (name, fingers, cutoff, _), x, n in zip(photos, changed, by_cutoff[best]):
                writer.writerow([experiment, name, fingers, sizes[name], cutoff, brightness, red, count(x, cutoff)[0]])
                writer.writerow([experiment + "_best", name, fingers, sizes[name], best, brightness, red, n])

        for name, fingers, cutoff, box in photos:
            for _ in range(RANDOM_LIGHTS):
                brightness, red = np.round(2 ** rng.uniform([-2, -0.75], [1, 0.75]), 3)
                x = counter["redness"](change_light(box, brightness, red, rng))
                writer.writerow(["random", name, fingers, sizes[name], cutoff, brightness, red, count(x, cutoff)[0]])
    print(f"{len(photos)} photos evaluated, results in {OUT}")


if __name__ == "__main__":
    main()
