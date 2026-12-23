"""What needs attention, in one list, worst first."""
from __future__ import annotations

from typing import Any

DISK_WARN, DISK_DANGER = 90.0, 95.0
CPU_HOT = 90.0


def find(reading: dict[str, Any], drives: list[dict[str, Any]]
         ) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []

    def add(level: str, text: str) -> None:
        out.append({"level": level, "text": text})

    for drive in drives:
        name = " ".join(filter(None, (drive.get("model"), drive["device"])))
        if drive.get("status") == "fail":
            add("danger", f"{name} is failing its SMART check. Copy anything "
                          "you need off it now and replace it.")
        elif drive.get("status") == "warning":
            add("warn", f"{name} reports {', '.join(drive['warnings'])}. "
                        "Make sure its files are backed up.")

    for volume in reading["storage"]["volumes"]:
        if volume["percent"] >= DISK_WARN:
            add("danger" if volume["percent"] >= DISK_DANGER else "warn",
                f"{volume['name']} is {volume['percent']:.0f}% full.")

    temperature = reading["cpu"]["temperature_c"]
    if temperature is not None and temperature >= CPU_HOT:
        add("warn", f"The CPU is at {temperature:.0f}°C. Check the fan and "
                    "that the vents are clear.")

    return sorted(out, key=lambda a: a["level"] != "danger")
