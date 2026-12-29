"""Memory, disk, listening ports and GPU memory. Memory and disk read /proc and statvfs directly; ports use one fixed ss
call and GPU memory two fixed nvidia-smi calls."""
import math
import os
import re

from wi.registry import Arg, Operation
from wi.result import FAILURE, WiError

# Docker and container questions belong to the Docker adapter.
NOT_CONTAINER = r"(?!.*\b(?:docker|containers?|podman)\b)(?<!docker )(?<!container )(?<!containers )(?<!podman )"
STATVFS = os.statvfs


def human(size):
    """Binary units with one decimal: 512 B, 1.5 KiB, 23.1 GiB."""
    if size < 1024:
        return f"{int(size)} B"
    value = float(size)
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        value /= 1024
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}"


def plural(count, word, many=None):
    return f"{count} " + (word if count == 1 else many or word + "s")


# --- memory -----------------------------------------------------------------------------------------------

def read_meminfo(root):
    values = {}
    try:
        with open(os.path.join(root, "meminfo"), encoding="ascii", errors="replace") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                if key in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree") and rest.split():
                    values[key] = int(rest.split()[0]) * 1024
    except (OSError, ValueError):
        pass
    if "MemTotal" not in values:
        raise WiError("unreadable", "Memory totals could not be read from /proc/meminfo.", "", FAILURE)
    return values


def read_processes(root):
    """Name and resident size per process. Only the name line of /proc/<pid>/status; never command lines."""
    groups = {}
    try:
        names = os.listdir(root)
    except OSError:
        return groups
    for pid in names:
        if not pid.isdigit():
            continue
        name = rss = None
        try:
            with open(os.path.join(root, pid, "status"), encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if line.startswith("Name:"):
                        name = line[5:].strip()
                    elif line.startswith("VmRSS:"):
                        rss = int(line[6:].split()[0]) * 1024
        except (OSError, ValueError, IndexError):
            continue                              # exited meanwhile or hidden by hidepid
        if name and rss:
            entry = groups.setdefault(name, {"process": name, "count": 0, "rss": 0})
            entry["count"] += 1
            entry["rss"] += rss
    return groups


def run_memory(args, ctx):
    root = ctx.env.get("WI_PROC_ROOT", "/proc")
    mem = read_meminfo(root)
    total, available = mem["MemTotal"], mem.get("MemAvailable", 0)
    groups = sorted(read_processes(root).values(), key=lambda g: (-g["rss"], g["process"]))
    rows = [{"process": g["process"], "count": g["count"], "memory": human(g["rss"]), "rss_bytes": g["rss"],
             "share": f"{100 * g['rss'] / total:.1f}%"} for g in groups[:args["limit"]]]
    notes = ["Resident memory summed per process name. Shared pages are counted once per process, so totals overstate."]
    if mem.get("SwapTotal"):
        notes.insert(0, f"Swap · {human(mem['SwapTotal'] - mem.get('SwapFree', 0))} of {human(mem['SwapTotal'])} used")
    return {"heading": ["Memory", f"{human(total - available)} of {human(total)} used", f"{human(available)} available"],
            "columns": [{"key": "process", "label": "PROCESS"}, {"key": "count", "label": "COUNT", "align": "right"},
                        {"key": "memory", "label": "MEMORY", "align": "right"},
                        {"key": "share", "label": "SHARE", "align": "right"}],
            "rows": rows, "empty": "No process memory could be read.", "notes": notes,
            "totals": {"total_bytes": total, "available_bytes": available}}


# --- disk -------------------------------------------------------------------------------------------------

PSEUDO = {"proc", "sysfs", "tmpfs", "devtmpfs", "devpts", "overlay", "squashfs", "cgroup", "cgroup2", "efivarfs",
          "securityfs", "debugfs", "tracefs", "configfs", "fusectl", "pstore", "bpf", "mqueue", "hugetlbfs",
          "autofs", "binfmt_misc", "ramfs", "nsfs", "rpc_pipefs", "selinuxfs", "devfs", "iso9660", "erofs"}
NEARLY_FULL = 90


def pseudo(fstype):
    return fstype in PSEUDO or fstype.startswith("fuse.") and fstype not in ("fuse.sshfs", "fuse.mergerfs")


def unescape(text):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), text)


def read_mounts(path):
    mounts = {}                                   # device -> shortest mount point
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                parts = line.split()
                if len(parts) < 3 or pseudo(parts[2]):
                    continue
                device, mount = unescape(parts[0]), unescape(parts[1])
                if device not in mounts or (len(mount), mount) < (len(mounts[device]), mounts[device]):
                    mounts[device] = mount
    except OSError:
        raise WiError("unreadable", f"Mounts could not be read from {path}.", "", FAILURE) from None
    return sorted(mounts.values())


def run_disk(args, ctx):
    rows = []
    for mount in read_mounts(ctx.env.get("WI_MOUNTS_FILE", "/proc/mounts")):
        try:
            st = STATVFS(mount)
        except OSError:
            continue                              # not reachable for this user, or stale
        if not st.f_blocks:
            continue
        size, free = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
        used = (st.f_blocks - st.f_bfree) * st.f_frsize
        percent = math.ceil(100 * used / (used + free)) if used + free else 0
        rows.append({"mount": mount, "size": human(size), "used": human(used), "free": human(free),
                     "use": f"{percent}%", "size_bytes": size, "used_bytes": used, "free_bytes": free,
                     "use_percent": percent})
    full = [r["mount"] for r in rows if r["use_percent"] >= NEARLY_FULL]
    return {"heading": ["Disk", "local", plural(len(rows), "filesystem")],
            "columns": [{"key": "mount", "label": "MOUNT"}] + [
                {"key": k, "label": k.upper() + ("%" if k == "use" else ""), "align": "right"}
                for k in ("size", "used", "free", "use")],
            "rows": rows, "empty": "No local filesystem could be read.",
            "notes": [f"{', '.join(full)} {'is' if len(full) == 1 else 'are'} {NEARLY_FULL}% full or more."] if full else []}


# --- ports ------------------------------------------------------------------------------------------------

SS = ["ss", "-H", "-l", "-t", "-u", "-n", "-p"]
USERS = re.compile(r'\("((?:[^"\\]|\\.)*)",pid=(\d+)')
NEED_ROOT = "Process names for other users' sockets need root; this query does not escalate."


def parse_ss(text):
    rows = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 5:
            continue
        address, _, port = fields[4].rpartition(":")
        address = address.strip("[]").partition("%")[0] or "*"
        if not port.isdigit():
            continue
        users = USERS.findall(" ".join(fields[6:]))
        names = list(dict.fromkeys(n for n, _ in users))
        row = {"proto": fields[0], "address": address, "port": int(port), "process": ", ".join(names),
               "pid": int(users[0][1]) if users else None}
        if row not in rows:                       # one socket shared by several descriptors is listed repeatedly
            rows.append(row)
    return rows


def run_port(args, ctx):
    done = ctx.run(SS, timeout=10)
    if done.returncode != 0:
        raise WiError("failed", "ss could not list sockets: " + (done.stderr.strip() or f"exit {done.returncode}"),
                      "", FAILURE)
    rows = [r for r in parse_ss(done.stdout) if args["port"] in (None, r["port"])]
    rows.sort(key=lambda r: (r["port"], r["proto"], r["address"]))
    heading = ["Ports", f"port {args['port']}" if args["port"] else "listening", plural(len(rows), "socket")]
    return {"heading": heading,
            "columns": [{"key": "proto", "label": "PROTO"}, {"key": "address", "label": "ADDRESS"},
                        {"key": "port", "label": "PORT", "align": "right"}, {"key": "process", "label": "PROCESS"},
                        {"key": "pid", "label": "PID", "align": "right"}],
            "rows": rows,
            "empty": f"Nothing is listening on port {args['port']}." if args["port"] else "Nothing is listening.",
            "notes": [NEED_ROOT] if any(not r["process"] for r in rows) else []}


# --- GPU memory -------------------------------------------------------------------------------------------

GPUS = ["nvidia-smi", "--query-gpu=index,uuid,name,memory.used,memory.total", "--format=csv,noheader,nounits"]
GPU_APPS = ["nvidia-smi", "--query-compute-apps=gpu_uuid,pid,used_memory,process_name", "--format=csv,noheader,nounits"]
MIB = 1024 * 1024
GPU_REST = "The rest is held by programs that only draw (the compositor, windows), which are not listed."


def csv_rows(text, fields):
    """Lines of nvidia-smi's CSV split into `fields` values; the last one keeps any commas of its own."""
    rows = (tuple(part.strip() for part in line.split(",", fields - 1)) for line in text.splitlines() if line.strip())
    return [row for row in rows if len(row) == fields]


def run_gpu(args, ctx):
    found = []
    for argv in (GPUS, GPU_APPS):
        done = ctx.run(argv, timeout=10)
        if done.returncode != 0:
            raise WiError("failed", "nvidia-smi could not read the GPU: " + (done.stderr.strip() or done.stdout.strip() or f"exit {done.returncode}")[:200],
                          "", FAILURE)
        found.append(done.stdout)
    gpus = [{"index": i, "uuid": u, "name": n, "used": int(used) * MIB, "total": int(total) * MIB}
            for i, u, n, used, total in csv_rows(found[0], 5) if used.isdigit() and total.isdigit()]
    if not gpus:
        raise WiError("unreadable", "nvidia-smi reported no GPU.", "", FAILURE)
    index, groups = {g["uuid"]: g["index"] for g in gpus}, {}
    for uuid, pid, used, name in csv_rows(found[1], 4):
        if not used.isdigit():
            continue                              # "[N/A]": a size the driver does not tell
        # The program's name only, never its command line.
        key = (index.get(uuid, "?"), os.path.basename(name.split()[0]) if name.split() else "?")
        entry = groups.setdefault(key, {"gpu": key[0], "process": key[1], "count": 0, "bytes": 0, "pid": int(pid) if pid.isdigit() else None})
        entry["count"] += 1
        entry["bytes"] += int(used) * MIB
    rows = [{"gpu": g["gpu"], "process": g["process"], "count": g["count"], "pid": g["pid"], "memory": human(g["bytes"]), "memory_bytes": g["bytes"]}
            for g in sorted(groups.values(), key=lambda g: (-g["bytes"], g["process"]))[:args["limit"]]]
    used, total = sum(g["used"] for g in gpus), sum(g["total"] for g in gpus)
    notes = [f"GPU {g['index']} · {g['name']} · {human(g['used'])} of {human(g['total'])} used" for g in gpus] if len(gpus) > 1 else []
    if used - sum(g["bytes"] for g in groups.values()) > 64 * MIB:
        notes.append(GPU_REST)
    return {"heading": ["GPU memory", f"{human(used)} of {human(total)} used", gpus[0]["name"] if len(gpus) == 1 else plural(len(gpus), "GPU")],
            "columns": [{"key": "gpu", "label": "GPU", "align": "right"}, {"key": "process", "label": "PROCESS"},
                        {"key": "count", "label": "COUNT", "align": "right"}, {"key": "pid", "label": "PID", "align": "right"},
                        {"key": "memory", "label": "MEMORY", "align": "right"}],
            "rows": rows, "empty": "No program is computing on the GPU.", "notes": notes,
            "totals": {"used_bytes": used, "total_bytes": total}}


PORT_PATTERNS = (
    r"\bport (?P<port>\d{1,5})\b",
    r"\blistening (?:on|to) (?:\S*:)?(?P<port>\d{1,5})\b",
    r"\b(?:listening|open|used) (?:tcp |udp )?(?:ports|sockets)\b",
    r"\bports? (?:are |that are )?(?:open|listening|in use)\b",
    r"\bwhat(?:'s| is) listening\b",
)

OPERATIONS = (
    Operation("system.memory", "Show which processes use the most memory.", "Memory", run_memory,
              args=(Arg("limit", "int", 10, minimum=1, maximum=50, help="Between 1 and 50."),),
              patterns=tuple(NOT_CONTAINER + p for p in (
                  r"\b(?:eating|using|hogging|consuming|taking|uses) (?:up )?(?:all )?(?:of )?(?:my |the )?(?:ram|memory)\b",
                  r"\bmost (?:ram|memory)\b",
                  r"\btop (?:(?P<limit>\d{1,2}) )?(?:memory|ram)(?: (?:processes|hogs|users|consumers))?\b",
                  r"\b(?:memory|ram) (?:is |usage |use )?(?:full|low|exhausted|usage|hogs?)\b",
                  r"\b(?:out of|low on|running out of) (?:memory|ram)\b",
                  r"\bhow much (?:memory|ram) (?:is|am i|are we|do i have|have i|does (?:this|my|the) (?:machine|system|computer|box|pc))\b")),
              examples=("what's eating my ram", "what is using the most memory"),
              command=lambda a: [["read", "/proc/meminfo", "/proc/<pid>/status"]]),
    Operation("system.disk", "Show free space on local filesystems.", "Disk", run_disk,
              patterns=tuple(NOT_CONTAINER + p for p in (
                  r"\bdisk (?:space|usage|full|free|is (?:full|filling))\b",
                  r"\b(?:free|left|remaining|available) (?:disk |storage )?space\b",
                  r"\b(?:space|storage) (?:left|free|remaining)\b",
                  r"\bhow much (?:disk |storage |free )?space (?:is|do i have|have i|am i|are we)\b",
                  r"\bis (?:my|the) (?:disk|drive|filesystem) (?:full|filling up)\b")),
              examples=("how much disk space do I have left", "is my disk full"),
              command=lambda a: [["read", "/proc/mounts"], ["statvfs", "<mount>"]]),
    Operation("system.port", "Show which process listens on a port, or list listening ports.", "Ports", run_port,
              args=(Arg("port", "int", None, minimum=1, maximum=65535, help="A port from 1 to 65535."),),
              patterns=tuple(NOT_CONTAINER + p for p in PORT_PATTERNS),
              examples=("which process is listening on port 8080", "show listening ports"),
              command=lambda a: [SS]),
    Operation("system.gpu", "Show GPU memory (VRAM) in use and which programs hold it.", "GPU memory", run_gpu,
              args=(Arg("limit", "int", 10, minimum=1, maximum=50, help="Between 1 and 50."),),
              patterns=tuple(NOT_CONTAINER + p for p in (
                  r"\b(?:eating|using|hogging|consuming|taking|uses|on|in) (?:up )?(?:all )?(?:of )?(?:my |the )?(?:vram|gpu memory|video memory|gpu ram|gpu)\b",
                  r"\b(?:vram|gpu memory|video memory) (?:is |usage|use|used|free|left|full|low)\b",
                  r"\bhow much (?:vram|gpu memory|video memory)\b")),
              examples=("what is using my vram", "how much gpu memory is free"),
              command=lambda a: [GPUS, GPU_APPS]),
)
