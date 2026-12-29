"""Docker queries: published ports, restarting containers and memory use, read from the local socket only.

Each query runs one fixed, narrow `docker` invocation. Names, ports, networks, state and counters are collected;
environment variables, labels, mounts and logs never are. A mapping does not prove that anything listens on the
port, and a wildcard bind does not mean it is reachable from outside, so nothing here claims either.
"""
import ipaddress
import json
import os
import re

from wi import render
from wi.registry import Arg, Operation
from wi.result import FAILURE, UNAVAILABLE, WiError

PORTS_ARGV = ["docker", "ps", "--no-trunc", "--format", "{{.ID}}\\t{{.Names}}\\t{{.Ports}}\\t{{.Networks}}"]
PS_ARGV = ["docker", "ps", "-a", "--no-trunc", "--format", "{{.ID}}\\t{{.Names}}\\t{{.State}}\\t{{.Status}}"]
INSPECT_PREFIX = ["docker", "inspect", "--type", "container", "--format",
                  "{{.Id}} {{.RestartCount}} {{.State.ExitCode}}"]
LIST_ARGV = ["docker", "ps", "--no-trunc", "--format", "{{.ID}}\\t{{.Names}}\\t{{.Image}}\\t{{.State}}\\t{{.Status}}"]
STATS_ARGV = ["docker", "stats", "--no-stream", "--format", "{{.Name}}\\t{{.MemUsage}}\\t{{.MemPerc}}\\t{{.CPUPerc}}"]
CONTAINER_ID = re.compile(r"[0-9a-f]{12,64}")
MAX_INSPECT = 200


# Shared by all three operations: where the answer comes from, running docker, and mapping its failures.

def current_context(env):
    base = env.get("DOCKER_CONFIG") or (os.path.join(env["HOME"], ".docker") if env.get("HOME") else "")
    try:
        with open(os.path.join(base, "config.json"), encoding="utf-8") as handle:
            return str(json.loads(handle.read(1 << 20)).get("currentContext") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def endpoint(ctx):
    """Return "local", or refuse. Reads the environment and one config file; runs nothing."""
    host = ctx.env.get("DOCKER_HOST", "").strip()
    if host and not host.startswith("unix://"):
        scheme = host.split("://", 1)[0] if "://" in host else "an unrecognised endpoint"
        raise remote_target(f"DOCKER_HOST points at a {scheme} endpoint")
    name = "" if host else ctx.env.get("DOCKER_CONTEXT", "").strip() or current_context(ctx.env)
    if name and name != "default":
        raise remote_target(f"the Docker context “{render.clean(name, True)[:60]}” is not the default one")
    return "local"


def remote_target(why):
    return WiError("remote_target", f"{why}. wi only reads the local Docker socket.",
                   "Unset DOCKER_HOST and DOCKER_CONTEXT (or switch to the default context) to query this machine.",
                   UNAVAILABLE)


def failure(done):
    text = (done.stderr or "").lower()
    if "permission denied" in text:
        return WiError("permission_denied", "This user may not read the Docker socket.",
                       "Docker access normally needs membership of the docker group, or rootless Docker.\n"
                       "wi never runs sudo for you.", UNAVAILABLE)
    if "cannot connect to the docker daemon" in text or "is the docker daemon running" in text:
        return WiError("daemon_unavailable", "The Docker daemon is not running or not reachable.",
                       "Start it (for example systemctl status docker) and ask again.", UNAVAILABLE)
    lines = [render.clean(line, True) for line in (done.stderr or "").splitlines() if line.strip()]
    detail = f": {lines[0][:200]}" if lines else ""
    return WiError("docker_failed", f"docker exited with status {done.returncode}{detail}", "", FAILURE)


def docker(ctx, argv, timeout=10, tolerate=False):
    """Run one fixed docker argv. `tolerate` returns non-zero results to callers that handle them."""
    try:
        done = ctx.run(argv, timeout=timeout)
    except WiError as error:
        if error.code != "missing_tool":
            raise
        raise WiError("missing_tool", "docker is not installed or not on PATH.",
                      "Install Docker, or run wi where the docker command is available.", UNAVAILABLE) from None
    if done.returncode != 0 and not (tolerate and done.stdout.strip()):
        raise failure(done)
    return done


def tabs(text, columns, ctx):
    """Split tab-separated lines. Lines of the wrong shape are skipped with one warning."""
    rows, skipped = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        fields = line.split("\t")
        if len(fields) == columns:
            rows.append(fields)
        else:
            skipped += 1
    if skipped:
        ctx.warn(f"Skipped {skipped} line{'s' if skipped != 1 else ''} of docker output that could not be read.")
    return rows


def plural(count, noun):
    return f"{count} {noun}" + ("" if count == 1 else "s")


def container_names(field):
    """Names are comma separated; legacy link aliases look like other/alias and are not names of this container."""
    names = [n for n in field.split(",") if n and "/" not in n]
    return names or [n for n in field.split(",") if n]


# docker.ports

def parse_entry(text):
    """One entry of the Ports column, or None. Published: 0.0.0.0:8080->80/tcp. Exposed only: 9090/tcp."""
    left, arrow, right = text.strip().partition("->")
    if not arrow:
        left, right = "", left
    cports, _, protocol = right.partition("/")
    ports = re.fullmatch(r"(\d{1,5})(?:-(\d{1,5}))?", cports)
    if not ports or not re.fullmatch(r"[a-z]{3,5}", protocol):
        return None
    entry = {"container_port": int(ports[1]), "container_port_end": int(ports[2]) if ports[2] else None,
             "protocol": protocol, "host_ip": None, "host_port": None, "host_port_end": None}
    if arrow:
        ip, _, hosts = left.rpartition(":")
        hosts = re.fullmatch(r"(\d{1,5})(?:-(\d{1,5}))?", hosts)
        try:
            address = ipaddress.ip_address(ip.strip("[]") or "0.0.0.0")
        except ValueError:
            return None
        if not hosts:
            return None
        entry.update(host_ip=str(address), host_port=int(hosts[1]), host_port_end=int(hosts[2]) if hosts[2] else None,
                     scope="loopback" if address.is_loopback else "wildcard" if address.is_unspecified else "specific",
                     family=f"ipv{address.version}")
    ends = [v for v in (entry["container_port"], entry["container_port_end"], entry["host_port"],
                        entry["host_port_end"]) if v is not None]
    return entry if all(1 <= v <= 65535 for v in ends) else None


def span(first, last):
    return f"{first}-{last}" if last else str(first)


def binding_row(container, entry):
    ip = f"[{entry['host_ip']}]" if entry["family"] == "ipv6" else entry["host_ip"]
    return {"binding": f"{ip}:{span(entry['host_port'], entry['host_port_end'])}", "container": container,
            "target": f"{span(entry['container_port'], entry['container_port_end'])}/{entry['protocol']}", **entry}


def exposed_row(container, entry):
    return {"container": container, "target": f"{span(entry['container_port'], entry['container_port_end'])}/"
            f"{entry['protocol']}", **{k: entry[k] for k in ("container_port", "container_port_end", "protocol")}}


def parse_ports(text, ctx):
    rows, exposed, host_network, bad = [], [], [], 0
    for _id, names, ports, networks in tabs(text, 4, ctx):
        container = ",".join(container_names(names))
        if "host" in networks.split(","):
            host_network.append(container)
        for part in re.split(r",\s*", ports.strip()) if ports.strip() else ():
            entry = parse_entry(part)
            if not entry:
                bad += 1
            elif entry["host_port"] is None:
                row = exposed_row(container, entry)
                if row not in exposed:
                    exposed.append(row)
            else:
                rows.append(binding_row(container, entry))
    if bad:
        ctx.warn(f"Skipped {plural(bad, 'port entry')} that could not be read.")
    return rows, exposed, host_network


def binding_order(row):
    address = ipaddress.ip_address(row["host_ip"])
    return (row["host_port"], address.version, int(address), row["container"], row["protocol"])


def keep_binding(row, f):
    port = f.get("port")
    return ((not f.get("scope") or row["scope"] == f["scope"])
            and (not f.get("family") or row["family"] == f["family"])
            and (not f.get("protocol") or row["protocol"] == f["protocol"])
            and (not f.get("container") or f["container"] in row["container"].lower())
            and (not port or row["host_port"] <= port <= (row["host_port_end"] or row["host_port"])
                 or row["container_port"] <= port <= (row["container_port_end"] or row["container_port"])))


def keep_exposed(row, f):
    """Exposed-only entries have no host address, so address filters hide them."""
    port = f.get("port")
    return (not f.get("scope") and not f.get("family")
            and (not f.get("protocol") or row["protocol"] == f["protocol"])
            and (not f.get("container") or f["container"] in row["container"].lower())
            and (not port or row["container_port"] <= port <= (row["container_port_end"] or row["container_port"])))


def ports_result(where, rows, exposed, host_network, f=None):
    """Build the result from complete rows, applying filter f. Headings say “n of total” while filtered."""
    f = {k: v for k, v in (f or {}).items() if v}
    total = len(rows)
    shown = sorted((r for r in rows if keep_binding(r, f)), key=binding_order)
    labels = [f["scope"]] if f.get("scope") else []
    labels += [f[k] for k in ("protocol", "family", "container") if f.get(k)]
    labels += [f"port {f['port']}"] if f.get("port") else []
    count = (f"{len(shown)} of {plural(total, 'published binding')}" if f else
             plural(total, "published binding"))
    sections = []
    if hidden := sorted((r for r in exposed if keep_exposed(r, f)), key=lambda r: (r["container"], r["target"])):
        sections.append({"title": "Exposed only", "rows": hidden, "columns": [
            {"key": "container", "label": "CONTAINER"}, {"key": "target", "label": "TARGET", "align": "right"}]})
    names = [n for n in host_network if not f.get("container") or f["container"] in n.lower()]
    return {"heading": ["Docker", where, count, *labels],
              "columns": [{"key": "binding", "label": "HOST BINDING"}, {"key": "container", "label": "CONTAINER"},
                          {"key": "target", "label": "TARGET", "align": "right"}],
              "rows": shown, "sections": sections, "host_network": host_network, "filtered": bool(f),
              "empty": (f"No published binding matches {', '.join(labels)}." + (
                  " This covers Docker only. Ask “which process is listening on port N” for host sockets."
                  if any(l.startswith("port ") for l in labels) else "")) if f else
                       "No running container publishes a port.",
              "notes": [f"{render.clean(n, True)} uses host networking; its ports are not listed here." for n in names]}


def ports_run(args, ctx):
    where = endpoint(ctx)
    rows, exposed, host_network = parse_ports(docker(ctx, PORTS_ARGV).stdout, ctx)
    f = {"scope": args["scope"] if args["scope"] != "all" else None,
         "protocol": args["protocol"] if args["protocol"] != "all" else None,
         "port": args["port"], "container": (args["container"] or "").lower() or None}
    return ports_result(where, rows, exposed, host_network, f)


SCOPE_WORDS = {"localhost": "loopback", "loopback": "loopback", "127.0.0.1": "loopback", "wildcard": "wildcard",
               "all interfaces": "wildcard", "0.0.0.0": "wildcard"}
LEAD = r"(?:(?:show|list|keep)(?: me)? )?(?:only|just)(?: (?:show|list))?(?: me)? (?:the )?"
TAIL = r"(?: (?:ones|only|bindings|ports|entries|container|containers))*"
ONLY = re.compile(LEAD + r"(?:(?P<scope>localhost|loopback|127\.0\.0\.1|wildcard|all interfaces|0\.0\.0\.0)|"
                  r"(?P<protocol>tcp|udp|sctp)|(?P<family>ipv4|ipv6)|port (?P<port>\d{1,5})|"
                  r"(?P<container>[a-z0-9][\w.-]*))" + TAIL + "$")
WHO = re.compile(r"(?:what|which|who|what container|which container)(?:'s| is| are)?"
                 r"(?: (?:using|use|uses|publishing|publishes|publish|exposing|exposes|owns|has|have|binding))+"
                 r"(?: port)? (?P<port>\d{1,5})(?: in docker)?$")


def refine(question, result):
    """Narrow the stored rows without asking docker again. None means this is not a filter wi recognises."""
    hit = ONLY.fullmatch(question) or WHO.fullmatch(question)
    rows = result.get("rows")
    if not hit or rows is None or "host_network" not in result or result["filtered"]:   # a filtered snapshot lacks rows
        return None
    found = {k: v for k, v in hit.groupdict().items() if v}
    f = {"scope": SCOPE_WORDS.get(found.get("scope")), "protocol": found.get("protocol"),
         "family": found.get("family"), "port": int(found["port"]) if "port" in found else None}
    if "port" in found and not 1 <= f["port"] <= 65535:
        return None
    if "container" in found:
        name = found["container"]
        known = [n.lower() for r in rows for n in r["container"].split(",")]
        known += [n.lower() for n in result["host_network"]]
        known += [r["container"].lower() for sec in result.get("sections", []) for r in sec["rows"]]
        if not any(name in n for n in known):
            return None
        f["container"] = name
    exposed = [r for sec in result.get("sections", []) for r in sec["rows"]]
    return ports_result(result["heading"][1], rows, exposed, result["host_network"], f)


# docker.restarting

def restarting_run(args, ctx):
    where = endpoint(ctx)
    listed = tabs(docker(ctx, PS_ARGV).stdout, 4, ctx)
    ids = [i for i, *_ in listed if CONTAINER_ID.fullmatch(i)][:MAX_INSPECT]
    counts = {}
    if ids:        # a container may disappear between the two calls; docker then reports it on stderr only
        done = docker(ctx, INSPECT_PREFIX + ids, timeout=15, tolerate=True)
        for line in done.stdout.splitlines():        # inspect does not expand \t, so its fields are space separated
            if hit := re.fullmatch(r"([0-9a-f]{12,64}) (\d+) (-?\d+)\s*", line):
                counts[hit[1]] = (int(hit[2]), int(hit[3]))
    rows = []
    for ident, names, state, status in listed:
        restarts, code = counts.get(ident, (None, None))
        state = state.strip().lower() or ("restarting" if status.lower().startswith("restarting") else "")
        unhealthy = "(unhealthy)" in status.lower()
        if state == "restarting" or unhealthy or restarts:
            rows.append({"container": ",".join(container_names(names)), "state": state, "restarts": restarts,
                         "exit_code": code, "unhealthy": unhealthy, "status": status})
    rows.sort(key=lambda r: (r["state"] != "restarting", -(r["restarts"] or 0), r["container"]))
    return {"heading": ["Docker", where, plural(len(rows), "container")],
            "columns": [{"key": "container", "label": "CONTAINER"}, {"key": "state", "label": "STATE"},
                        {"key": "restarts", "label": "RESTARTS", "align": "right"},
                        {"key": "status", "label": "STATUS"}],
            "rows": rows, "empty": "No container is restarting."}


# docker.containers

def containers_argv(args):
    return LIST_ARGV[:2] + (["-a"] if args.get("all") else []) + LIST_ARGV[2:]


def containers_run(args, ctx):
    where = endpoint(ctx)
    rows = [{"container": ",".join(container_names(names)), "image": image.split("@")[0], "state": state.strip().lower(),
             "status": status}
            for _, names, image, state, status in tabs(docker(ctx, containers_argv(args)).stdout, 5, ctx)]
    rows.sort(key=lambda r: (r["state"] != "running", r["container"]))
    running = sum(r["state"] == "running" for r in rows)
    count = f"{plural(len(rows), 'container')}, {running} running" if args["all"] else plural(running, "running container")
    return {"heading": ["Docker", where, count],
            "columns": [{"key": "container", "label": "CONTAINER"}, {"key": "image", "label": "IMAGE"},
                        {"key": "state", "label": "STATE"}, {"key": "status", "label": "STATUS"}],
            "rows": rows, "empty": "No containers." if args["all"] else "No container is running.",
            "notes": [] if args["all"] or not rows else ["Running containers only. Ask for “all containers” to include stopped ones."]}


def containers_defaults(question):
    return {"all": bool(re.search(r"\b(?:all|every|stopped|exited|dead|down)\b", question))}


# docker.memory

UNITS = {"b": 1, "kb": 1000, "mb": 1000 ** 2, "gb": 1000 ** 3, "tb": 1000 ** 4,
         "kib": 1024, "mib": 1024 ** 2, "gib": 1024 ** 3, "tib": 1024 ** 4}


def to_bytes(text):
    hit = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([A-Za-z]*)\s*", text)
    if not hit or hit[2].lower() not in UNITS:
        return None
    return int(float(hit[1]) * UNITS[hit[2].lower()])


def human(size):
    if size < 1024:
        return f"{size} B"
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        size /= 1024
        if size < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}"


def percent(text):
    try:
        return float(text.strip().rstrip("%"))
    except ValueError:
        return None


def memory_run(args, ctx):
    where = endpoint(ctx)
    rows = []
    for name, usage, mem, cpu in tabs(docker(ctx, STATS_ARGV, timeout=15).stdout, 4, ctx):
        used, _, limit = usage.partition(" / ")
        if (size := to_bytes(used)) is None:
            continue
        share, cpu_share = percent(mem), percent(cpu)
        rows.append({"container": name, "memory": human(size), "memory_bytes": size, "limit_bytes": to_bytes(limit),
                     "of_limit": f"{share:.1f}%" if share is not None else "-", "memory_percent": share,
                     "cpu": f"{cpu_share:.1f}%" if cpu_share is not None else "-", "cpu_percent": cpu_share})
    rows.sort(key=lambda r: (-r["memory_bytes"], r["container"]))
    shown = rows[:args["limit"]]
    count = plural(len(shown), "container") if len(shown) == len(rows) else \
        f"top {len(shown)} of {plural(len(rows), 'container')}"
    return {"heading": ["Docker", where, count, "by memory"],
            "columns": [{"key": "container", "label": "CONTAINER"}, {"key": "memory", "label": "MEMORY", "align": "right"},
                        {"key": "of_limit", "label": "OF LIMIT", "align": "right"},
                        {"key": "cpu", "label": "CPU", "align": "right"}],
            "rows": shown, "empty": "No container is running."}


# Questions

def ports_defaults(question):
    """Words that set arguments without being part of a pattern: localhost, udp, “port 8080”."""
    found = {}
    if scope := re.search(r"\b(localhost|loopback|127\.0\.0\.1|wildcard|all interfaces|0\.0\.0\.0)\b", question):
        found["scope"] = SCOPE_WORDS[scope[1]]
    if protocol := re.search(r"\b(tcp|udp|sctp)\b", question):
        found["protocol"] = protocol[1]
    if port := re.search(r"\bport (\d{1,5})\b", question):
        found["port"] = port[1]
    if name := re.search(r"\bcontainer (?:named |called )?([a-z0-9][\w.-]*)$", question):
        found["container"] = name[1]
    return found


def memory_defaults(question):
    top = re.search(r"\b(?:top|first|biggest|largest) (\d{1,3})\b", question)
    return {"limit": top[1]} if top else {}


SUBJECT = r"(?:docker|containers?)"
RESTART = r"(?:restarting|restarted|crash-?\s?loop\w*|crashing|unhealthy|flapping)"
MEMORY = r"(?:memory|ram)"

OPERATIONS = (
    Operation(
        "docker.ports", "Which ports running Docker containers publish on this machine.", "Docker", ports_run,
        args=(Arg("scope", "choice", "all", choices=("all", "loopback", "wildcard", "specific"),
                  help="Which host addresses to list."),
              Arg("port", "int", None, minimum=1, maximum=65535, help="A host or container port number."),
              Arg("protocol", "choice", "all", choices=("all", "tcp", "udp", "sctp"), help="Transport protocol."),
              Arg("container", "str", None, pattern=r"[\w.-]{1,64}", help="Part of a container name.")),
        patterns=(rf"\bports?\b.*\b{SUBJECT}\b", rf"\b{SUBJECT}\b.*\bports?\b",
                  r"\bwhich containers? (?:publish\w*|expos\w*|us\w*|has|have|own\w*) (?:port )?(?P<port>\d{1,5})$"),
        examples=("show me all the ports in use by docker containers", "docker ports on localhost",
                  "which container publishes port 8080"),
        command=lambda args: [PORTS_ARGV], target=lambda args, ctx: endpoint(ctx), refine=refine,
        defaults=ports_defaults),
    Operation(
        "docker.restarting", "Containers that are restarting, have restarted or report unhealthy.", "Docker",
        restarting_run,
        patterns=(rf"\b{RESTART}\b.*\b{SUBJECT}\b", rf"\b{SUBJECT}\b.*\b{RESTART}\b"),
        examples=("what containers are restarting", "which containers keep restarting"),
        command=lambda args: [PS_ARGV, INSPECT_PREFIX + ["<container ids from the first command>"]],
        target=lambda args, ctx: endpoint(ctx)),
    Operation(
        "docker.containers", "List Docker containers and whether they are running.", "Docker", containers_run,
        args=(Arg("all", "bool", False, help="Include stopped containers."),),
        patterns=(r"\b(?:containers?|docker)\b.*\b(?:up|running|active|alive|started|stopped|exited|dead|down)$",
                  r"\b(?:running|active|live|stopped|exited|dead) (?:docker )?containers?\b",
                  r"^(?:(?:show|list|what are)(?: me)? )?(?:all )?(?:my |the )?(?:docker )?containers$",
                  r"\b(?:what|which) (?:docker )?containers (?:are there|do i have|exist|are on this machine)\b",
                  r"\bdocker ps\b"),
        examples=("what containers are up", "show me all containers", "which containers are running"),
        command=containers_argv, target=lambda args, ctx: endpoint(ctx), defaults=containers_defaults),
    Operation(
        "docker.memory", "The Docker containers using the most memory right now.", "Docker", memory_run,
        args=(Arg("limit", "int", 10, minimum=1, maximum=50, help="How many containers to show (1 to 50)."),),
        patterns=(rf"\b{SUBJECT}\b.*\b{MEMORY}\b", rf"\b{MEMORY}\b.*\b{SUBJECT}\b"),
        examples=("which containers are using the most memory",),
        command=lambda args: [STATS_ARGV], target=lambda args, ctx: endpoint(ctx), defaults=memory_defaults),
)
