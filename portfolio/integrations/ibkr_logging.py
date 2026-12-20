"""Summarize current worker quotes without counting saved prices as active."""

from collections import defaultdict
from time import monotonic


def coverage(label, statuses):
    groups = defaultdict(list)
    for symbol, status in sorted(statuses.items()):
        groups[status].append(symbol)
    available = sum(len(groups.get(mode, ())) for mode in
                    ("live", "delayed", "frozen", "delayed frozen"))
    parts = [f"{label} {available}/{len(statuses)} with quotes"]
    for mode, symbols in groups.items():
        detail = str(len(symbols)) if label == "Bonds" else ", ".join(symbols)
        parts.append(f"{mode}: {detail}")
    return " | ".join(parts)


class FeedLog:
    def __init__(self, write):
        self.write = write
        self.last = None
        self.next_report = 0

    def report(self, now, *sections):
        tick = monotonic()
        if sections != self.last or tick >= self.next_report:
            self.write(f"[{now:%H:%M:%S %Z}] Gateway connected | " + " | ".join(sections))
            self.last = sections
            self.next_report = tick + 60
