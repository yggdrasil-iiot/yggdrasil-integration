"""Five moments, three programs, a few readings and results: is there any history that fits them and that selected.py shuts out?

Writes down every history and asks each of them, so a judge that guesses right is found out too. Knows nothing of how selected.py goes about it."""

import itertools
import types

from selected import Selected

MOMENTS, P = range(5), "P"
STEPS = [(program, more) for program in "PQR" for more in (0, 1, 2)]  # the same program selected again counts or does not
HISTORIES = []  # [(program, count) at every moment]: a change raises the count by one at least
for first in "PQR":
    for steps in itertools.product(STEPS, repeat=len(MOMENTS) - 1):
        of = [(first, 3)]
        for program, more in steps:
            if more not in ((0, 1) if program == of[-1][0] else (1, 2)):
                break
            of.append((program, of[-1][1] + more))
        else:
            HISTORIES.append(of)


def records(rng):
    """What one history leaves behind when rows are lost and clocks are off by up to a moment. In ms, a moment is a second."""
    history = rng.choice(HISTORIES)
    while all(p != P for p, _ in history):
        history = rng.choice(HISTORIES)

    def written(moment):
        error = rng.choice((0, 0, 0, 1))
        return (moment + rng.randint(-error, error)) * 1000, error * 1000

    readings = [(written(m), *history[m]) for m in MOMENTS if rng.random() < .8]
    results = [(written(m), history[m][0]) for m in MOMENTS if rng.random() < .4]
    at, error = written(rng.choice([m for m in MOMENTS if history[m][0] == P]))
    return readings, results, (at - error, at + error)


def fits(history, readings):
    """Whether the history can have left the readings, in the order of their numbers."""
    at = -1
    for (time, error), program, count in readings:
        at = next((m for m in MOMENTS if m > at and abs(m * 1000 - time) <= error and history[m] == (program, count)), None)
        if at is None:
            return False
    return True


def wrong(rng):
    """What selected.py says of made-up records and what one of the histories that fit them denies."""
    readings, results, window = records(rng)
    errors = {("programs", n): e for n, ((_, e), _, _) in enumerate(readings)} | {("tightenings", n): e for n, ((_, e), _) in enumerate(results)}
    rows = {"programs": [{"tool": "T", "program": p, "readAt": (t, "programs", n), "readNumber": n, "session": "s", "quality": "good", "selectionCount": c, "row": n} for n, ((t, _), p, c) in enumerate(readings)],
            "tightenings": [{"tool": "T", "program": p, "startedAt": (t, "tightenings", n), "row": 100 + n} for n, ((t, _), p) in enumerate(results)]}
    plant = types.SimpleNamespace(at={"T": "S"}, t=rows, columns={"programs": ("quality",)}, note=lambda *_, **__: None, said=lambda *_: [{}],
                                  span=lambda _, __, at: (at[0] - errors[at[1:]], at[0] + errors[at[1:]]))
    selected = Selected(plant, "T")
    found, out = selected.stretch(P, [window]), []
    if selected.wrong:
        out.append(("contradiction", selected.wrong[0][1]))
    if found is None:
        return [*out, ("the window is shut out",)], False
    may, certain = found
    sure = [n for n, ((t, e), _) in enumerate(results) if certain((t - e, t + e), 100 + n)]
    for history in HISTORIES:
        if not fits(history, readings):
            continue
        started = [[m for m in MOMENTS if abs(m * 1000 - t) <= e and history[m][0] == p] for (t, e), p in results]
        if not all(started):
            continue
        for seen in MOMENTS:
            if history[seen][0] != P or not window[0] <= seen * 1000 <= window[1]:
                continue
            a = b = seen
            while a and history[a - 1][0] == P:
                a -= 1
            while b + 1 < len(MOMENTS) and history[b + 1][0] == P:
                b += 1
            if any(not any(x <= m * 1000 <= y for x, y in may) for m in range(a, b + 1)):
                out.append(("shut out", history, seen))
            if any(not a <= m <= b for n in sure for m in started[n]):
                out.append(("confirmed without ground", history, seen))
            if out:
                return [*out, readings, results, window], bool(sure)
    return out, bool(sure)
