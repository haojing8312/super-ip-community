"""Exact release targets for the current executable; no cross-platform fallback."""
from __future__ import annotations

from dataclasses import dataclass
import platform
import struct
import sys


@dataclass(frozen=True)
class ClientTarget:
    platform: str
    arch: str
    channel: str = "stable"


WINDOWS = ClientTarget("windows", "x64")
MAC_ARM = ClientTarget("macos", "arm64")
MAC_INTEL = ClientTarget("macos", "x64")
SUPPORTED = (WINDOWS, MAC_ARM, MAC_INTEL)


def current_target(*, system: str | None = None, machine: str | None = None,
                   pointer_bits: int | None = None) -> ClientTarget:
    """The Python process architecture also keeps Rosetta installs on x64."""
    system = sys.platform if system is None else system
    machine = platform.machine().lower() if machine is None else machine.lower()
    pointer_bits = struct.calcsize("P") * 8 if pointer_bits is None else pointer_bits
    if pointer_bits != 64:
        raise ValueError("Unsupported client architecture")
    arch = {"amd64": "x64", "x86_64": "x64", "x64": "x64",
            "arm64": "arm64", "aarch64": "arm64"}.get(machine)
    selected = ClientTarget("windows" if system == "win32" else "macos" if system == "darwin" else "", arch or "")
    if selected not in SUPPORTED:
        raise ValueError("Unsupported client platform or architecture")
    return selected
