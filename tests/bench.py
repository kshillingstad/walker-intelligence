#!/usr/bin/env python3
"""Repeatable timings for the installed wi binary. Usage: tests/bench.py /path/to/wi [runs]

Each case starts a fresh process, so every figure includes interpreter start. "first" is the first
run of a case in this invocation; p50 and p95 are over the remaining runs with a warm page cache.
Docker is replaced by a fixture script so the numbers measure wi rather than the daemon.
"""
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time

PORTS = "\n".join(f"{i:012x}\tsvc{i}\t127.0.0.1:{5000 + i}->{80 + i}/tcp, [::1]:{5000 + i}->{80 + i}/tcp\tbridge"
                  for i in range(20))


def log(size):
    filler = "building '/nix/store/00000000000000000000000000000000-example.drv'...\n"
    head = "error: undefined variable 'theme'\n       at /etc/example/modules/ui.nix:12:5:\n"
    tail = "error: builder for '/nix/store/00000000000000000000000000000000-example.drv' failed with exit code 1\n"
    return head + filler * ((size - len(head) - len(tail)) // len(filler)) + tail


def measure(argv, env, stdin, runs):
    times, peak = [], 0
    for _ in range(runs):
        start = time.perf_counter()
        child = subprocess.Popen(argv, env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        child.stdin.write(stdin)
        child.stdin.close()
        _, status, usage = os.wait4(child.pid, 0)
        child.returncode = os.waitstatus_to_exitcode(status)
        times.append((time.perf_counter() - start) * 1000)
        peak = max(peak, usage.ru_maxrss)
    rest = sorted(times[1:])
    return {"first_ms": round(times[0], 1), "p50_ms": round(statistics.median(rest), 1),
            "p95_ms": round(rest[min(len(rest) - 1, int(len(rest) * 0.95))], 1), "peak_rss_mib": round(peak / 1024, 1),
            "exit": child.returncode}


def main():
    wi, runs = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 40
    with tempfile.TemporaryDirectory() as tmp:
        fake = Path(tmp) / "bin"
        fake.mkdir()
        (fake / "docker").write_text("#!/bin/sh\ncat <<'EOF'\n" + PORTS + "\nEOF\n")
        (fake / "docker").chmod(0o755)
        env = {"HOME": tmp, "XDG_RUNTIME_DIR": tmp, "PATH": f"{fake}:/usr/bin:/bin:" + os.environ.get("PATH", ""),
               "WI_ENABLE": "*", "WI_SESSION": "bench", "NO_COLOR": "1"}
        cases = {
            "wi --version": ([wi, "--version"], b""),
            "wi status --json": ([wi, "status", "--json"], b""),
            "wi query docker ports (20 containers, fixture)": ([wi, "query", "-"], b"show me all the ports in use by docker containers"),
            "wi query follow-up filter": ([wi, "query", "-"], b"only show localhost"),
            "wi query no match": ([wi, "query", "-"], b"compose a sonnet about turnips"),
            "wi explain 64 KiB log": ([wi, "explain"], log(64 * 1024).encode()),
            "wi explain 8 MiB log": ([wi, "explain"], log(8 * 1024 * 1024).encode()),
        }
        results = {name: measure(argv, env, stdin, runs if "8 MiB" not in name else max(5, runs // 8))
                   for name, (argv, stdin) in cases.items()}
    cpu = next((l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name")), "unknown")
    print(json.dumps({"platform": platform.platform(), "cpu": cpu, "python": platform.python_version(),
                      "runs": runs, "results": results}, indent=2))


if __name__ == "__main__":
    main()
