import json
from pathlib import Path
import unittest

from wi import intent, registry, render
from wi.queries import docker
from wi.result import UNAVAILABLE, WiError

FIXTURES = Path(__file__).parent / "fixtures" / "docker"


def fixture(name):
    return (FIXTURES / name).read_text()


class Runner:
    """Answer docker argv from fixtures, keyed by sub-command, and remember every call."""

    def __init__(self, ports="ports_mixed.txt", ps="restarting_ps.txt", inspect="restarting_inspect.txt",
                 stats="memory_stats.txt", fail=None, missing=False):
        self.out = {"ps": fixture(ports), "stats": fixture(stats), "inspect": fixture(inspect)}
        self.calls, self.fail, self.missing, self.ps = [], fail, missing, ps

    def __call__(self, argv, timeout=10):
        self.calls.append(argv)
        if self.missing:
            raise WiError("missing_tool", "docker is not installed or not on PATH.", "", UNAVAILABLE)
        if self.fail:
            return registry.Completed(1, "", fixture(self.fail))
        sub = argv[1]
        if sub == "ps" and "-a" in argv:
            return registry.Completed(0, fixture(self.ps), "")
        return registry.Completed(0, self.out[sub], "")


def ctx(runner=None, env=None):
    return registry.Ctx(env={"HOME": "/nonexistent", **(env or {})}, runner=runner or Runner())


OPS = {op.name: op for op in docker.OPERATIONS}


def run(name, ctx_, **args):
    op = OPS[name]
    return op.run(op.validate(args), ctx_)


EXPECTED = [  # binding, container, target, scope, family
    ("0.0.0.0:3868", "cache,cache-alias", "3868/sctp", "wildcard", "ipv4"),
    ("[::1]:5353", "dns", "53/udp", "loopback", "ipv6"),
    ("127.0.0.1:5432", "postgres", "5432/tcp", "loopback", "ipv4"),
    ("0.0.0.0:6000-6010", "dns", "6000-6010/udp", "wildcard", "ipv4"),
    ("192.168.1.5:6379", "cache,cache-alias", "6379/tcp", "specific", "ipv4"),
    ("[fe80::1]:6379", "cache,cache-alias", "6379/tcp", "specific", "ipv6"),
    ("0.0.0.0:8080", "web", "80/tcp", "wildcard", "ipv4"),
    ("[::]:8080", "web", "80/tcp", "wildcard", "ipv6"),
    ("0.0.0.0:9090", "prometheus", "9090/tcp", "wildcard", "ipv4"),
]


def simple(result):
    return [(r["binding"], r["container"], r["target"], r["scope"], r["family"]) for r in result["rows"]]


class Ports(unittest.TestCase):
    def test_every_binding_sorted(self):
        result = run("docker.ports", ctx())
        self.assertEqual(simple(result), EXPECTED)
        self.assertEqual(result["heading"], ["Docker", "local", "9 published bindings"])

    def test_typed_fields(self):
        rows = {r["binding"]: r for r in run("docker.ports", ctx())["rows"]}
        udp = rows["0.0.0.0:6000-6010"]
        self.assertEqual((udp["host_port"], udp["host_port_end"], udp["container_port"], udp["container_port_end"],
                          udp["protocol"], udp["host_ip"]), (6000, 6010, 6000, 6010, "udp", "0.0.0.0"))
        v6 = rows["[::]:8080"]
        self.assertEqual((v6["host_ip"], v6["host_port"], v6["host_port_end"], v6["container_port"]), ("::", 8080, None, 80))

    def test_exposed_only_and_host_network(self):
        result = run("docker.ports", ctx())
        self.assertEqual([r["target"] for r in result["sections"][0]["rows"]], ["9090/tcp"])
        self.assertEqual(result["sections"][0]["rows"][0]["container"], "web")
        self.assertEqual(result["notes"], ["sniffer uses host networking; its ports are not listed here."])
        self.assertNotIn("sniffer", [r["container"] for r in result["rows"]])

    def test_text_layout(self):
        text = render.render_result(run("docker.ports", ctx()), render.Style())
        lines = text.splitlines()
        self.assertEqual(lines[0], "Docker · local · 9 published bindings")
        self.assertEqual(lines[1], "")
        self.assertTrue(lines[2].startswith("HOST BINDING"))
        self.assertIn("Exposed only", lines)
        self.assertIn("[::]:8080", text)
        row = next(l for l in lines if l.startswith("127.0.0.1:5432"))
        self.assertTrue(row.endswith("5432/tcp"))
        self.assertTrue(next(l for l in lines if l.startswith("0.0.0.0:8080")).endswith("  80/tcp"))

    def test_empty(self):
        result = run("docker.ports", ctx(Runner(ports="ports_empty.txt")))
        self.assertEqual(result["heading"], ["Docker", "local", "0 published bindings"])
        self.assertEqual(result["empty"], "No running container publishes a port.")
        self.assertIn("No running container", render.render_result(result, render.Style()))

    def test_singular(self):
        result = run("docker.ports", ctx(Runner(ports="ports_hostile.txt")))
        self.assertEqual(result["heading"][2], "1 published binding")

    def test_hostile_name_is_escaped(self):
        result = run("docker.ports", ctx(Runner(ports="ports_hostile.txt")))
        self.assertIn("\x1b", result["rows"][0]["container"])        # kept as data
        text = render.render_result(result, render.Style(True))
        self.assertNotIn("\x1b]", text)
        self.assertNotIn("\x9b", text)
        self.assertNotIn("\x07", text)
        self.assertEqual(text.count("\x1b"), text.count("\x1b[1m") + text.count("\x1b[2m") + text.count("\x1b[0m"))
        self.assertNotIn("\x1b", render.render_result(result, render.Style(False)))

    def test_json_serialisable(self):
        result = run("docker.ports", ctx())
        self.assertEqual(json.loads(json.dumps(result)), result)

    def test_one_narrow_command(self):
        runner = Runner()
        run("docker.ports", ctx(runner))
        self.assertEqual(runner.calls, [docker.PORTS_ARGV])
        self.assertEqual(OPS["docker.ports"].commands({}), [docker.PORTS_ARGV])
        self.assertNotIn("inspect", " ".join(docker.PORTS_ARGV))

    def test_fresh_filters(self):
        loop = run("docker.ports", ctx(), scope="loopback")
        self.assertEqual([r["binding"] for r in loop["rows"]], ["[::1]:5353", "127.0.0.1:5432"])
        self.assertEqual(loop["heading"], ["Docker", "local", "2 of 9 published bindings", "loopback"])
        self.assertEqual(loop["sections"], [])
        self.assertEqual([r["binding"] for r in run("docker.ports", ctx(), protocol="sctp")["rows"]], ["0.0.0.0:3868"])
        self.assertEqual([r["binding"] for r in run("docker.ports", ctx(), port=6005)["rows"]], ["0.0.0.0:6000-6010"])
        self.assertEqual([r["binding"] for r in run("docker.ports", ctx(), port=80)["rows"]], ["0.0.0.0:8080", "[::]:8080"])
        self.assertEqual(len(run("docker.ports", ctx(), container="CACHE")["rows"]), 3)

    def test_argument_validation(self):
        for bad in ({"port": 0}, {"port": 70000}, {"scope": "world"}, {"protocol": "icmp"}, {"container": "a b;c"}):
            with self.assertRaises(WiError):
                OPS["docker.ports"].validate(bad)

    def test_unparsable_entries_warn(self):
        runner = Runner()
        runner.out["ps"] = "id\tweb\t0.0.0.0:99999->80/tcp, junk, 0.0.0.0:80->80/tcp\tbridge\nbroken line\n"
        c = ctx(runner)
        self.assertEqual(len(run("docker.ports", c)["rows"]), 1)
        self.assertEqual(len(c.warnings), 2)


class Refine(unittest.TestCase):
    def setUp(self):
        self.runner = Runner()
        self.result = run("docker.ports", ctx(self.runner))
        self.runner.calls.clear()
        self.refine = OPS["docker.ports"].refine

    def bindings(self, question):
        view = self.refine(question, self.result)
        self.assertIsNotNone(view, question)
        return [r["binding"] for r in view["rows"]], view

    def test_localhost_phrasings(self):
        for q in ("only show localhost", "only loopback", "just localhost ones", "show only localhost", "only localhost"):
            bindings, view = self.bindings(q)
            self.assertEqual(bindings, ["[::1]:5353", "127.0.0.1:5432"], q)
        self.assertEqual(view["heading"], ["Docker", "local", "2 of 9 published bindings", "loopback"])

    def test_wildcard_and_protocol(self):
        self.assertEqual(len(self.bindings("only wildcard")[0]), 5)
        self.assertEqual(self.bindings("only tcp")[0],
                         ["127.0.0.1:5432", "192.168.1.5:6379", "[fe80::1]:6379", "0.0.0.0:8080", "[::]:8080", "0.0.0.0:9090"])
        self.assertEqual(self.bindings("only udp")[0], ["[::1]:5353", "0.0.0.0:6000-6010"])
        self.assertEqual(self.bindings("just the sctp ones")[0], ["0.0.0.0:3868"])

    def test_ipv6(self):
        bindings, view = self.bindings("only ipv6")
        self.assertEqual(bindings, ["[::1]:5353", "[fe80::1]:6379", "[::]:8080"])
        self.assertEqual(view["sections"], [])
        self.assertEqual(len(self.bindings("only ipv4")[0]), 6)

    def test_port_questions(self):
        for q in ("what's using port 8080", "what publishes 8080", "who has 8080", "which container is using port 8080"):
            self.assertEqual(self.bindings(q)[0], ["0.0.0.0:8080", "[::]:8080"], q)
        bindings, view = self.bindings("what's using port 9090")
        self.assertEqual(bindings, ["0.0.0.0:9090"])
        self.assertEqual([r["container"] for r in view["sections"][0]["rows"]], ["web"])    # exposed port 9090 of web
        self.assertEqual(view["heading"][3], "port 9090")

    def test_container_name(self):
        bindings, view = self.bindings("only postgres")
        self.assertEqual(bindings, ["127.0.0.1:5432"])
        self.assertEqual(view["heading"], ["Docker", "local", "1 of 9 published bindings", "postgres"])
        self.assertEqual(self.bindings("only the cache container")[0], ["0.0.0.0:3868", "192.168.1.5:6379", "[fe80::1]:6379"])
        self.assertEqual(view["notes"], [])
        sniffer = self.refine("only sniffer", self.result)
        self.assertEqual((sniffer["rows"], len(sniffer["notes"])), ([], 1))

    def test_empty_filter_is_a_result(self):
        view = self.refine("what's using port 1234", self.result)
        self.assertEqual(view["rows"], [])
        self.assertTrue(view["empty"].startswith("No published binding matches port 1234. This covers Docker only."))
        self.assertIn("No published binding matches", render.render_result(view, render.Style()))

    def test_unrecognised_returns_none(self):
        for q in ("which process is listening on port 8080", "how much disk space do I have left", "only the lonely",
                  "only show failing ones", "what's using port 99999", "what's using memory", "show me the underlying command",
                  "only", "tell me about nginx", "export that as json"):
            self.assertIsNone(self.refine(q, self.result), q)

    def test_no_runner_calls_and_json(self):
        for q in ("only localhost", "only tcp", "what's using port 8080", "only web"):
            view = self.refine(q, self.result)
            self.assertEqual(json.loads(json.dumps(view)), view)
        self.assertEqual(self.runner.calls, [])


class Targets(unittest.TestCase):
    def target(self, env, home=None, config=None):
        c = ctx(env=env)
        return docker.endpoint(c), c.runner.calls

    def test_local_variants(self):
        for env in ({}, {"DOCKER_HOST": "unix:///run/user/1000/docker.sock"}, {"DOCKER_CONTEXT": "default"},
                    {"DOCKER_HOST": "unix:///x.sock", "DOCKER_CONTEXT": "remote"}):
            where, calls = self.target(env)
            self.assertEqual((where, calls), ("local", []), env)

    def test_remote_refused_without_running(self):
        for env in ({"DOCKER_HOST": "tcp://203.0.113.5:2375"}, {"DOCKER_HOST": "ssh://user@example.invalid"},
                    {"DOCKER_CONTEXT": "staging"}):
            runner = Runner()
            with self.assertRaises(WiError) as caught:
                run("docker.ports", ctx(runner, env))
            self.assertEqual((caught.exception.code, caught.exception.exit), ("remote_target", UNAVAILABLE))
            self.assertEqual(runner.calls, [])
            self.assertNotIn("user@", caught.exception.message)
            with self.assertRaises(WiError):
                OPS["docker.ports"].target({}, ctx(runner, env))

    def test_config_context(self):
        import tempfile
        with tempfile.TemporaryDirectory() as home:
            Path(home, ".docker").mkdir()
            Path(home, ".docker", "config.json").write_text('{"currentContext": "staging"}')
            with self.assertRaises(WiError) as caught:
                docker.endpoint(registry.Ctx(env={"HOME": home}))
            self.assertEqual(caught.exception.code, "remote_target")
            Path(home, "alt").mkdir()
            Path(home, "alt", "config.json").write_text('{"currentContext": "default"}')
            self.assertEqual(docker.endpoint(registry.Ctx(env={"HOME": home, "DOCKER_CONFIG": home + "/alt"})), "local")
            Path(home, "alt", "config.json").write_text("not json")
            self.assertEqual(docker.endpoint(registry.Ctx(env={"DOCKER_CONFIG": home + "/alt"})), "local")


class Errors(unittest.TestCase):
    def error(self, runner, name="docker.ports"):
        with self.assertRaises(WiError) as caught:
            run(name, ctx(runner))
        return caught.exception

    def test_denied(self):
        for name in OPS:
            error = self.error(Runner(fail="denied.txt"), name)
            self.assertEqual((error.code, error.exit), ("permission_denied", UNAVAILABLE))
            self.assertIn("docker group", error.hint)
            self.assertNotIn("sudo docker", error.hint)

    def test_daemon_down(self):
        error = self.error(Runner(fail="daemon_down.txt"))
        self.assertEqual((error.code, error.exit), ("daemon_unavailable", UNAVAILABLE))

    def test_missing(self):
        error = self.error(Runner(missing=True))
        self.assertEqual((error.code, error.exit), ("missing_tool", UNAVAILABLE))
        self.assertIn("Install Docker", error.hint)

    def test_unknown_failure_uses_first_cleaned_line(self):
        runner = lambda argv, timeout=10: registry.Completed(125, "", "\x1b[31mflag provided\x1b[0m but wrong\nsecond line\n")
        error = self.error(runner)
        self.assertEqual(error.code, "docker_failed")
        self.assertIn("flag provided but wrong", error.message)
        self.assertNotIn("second", error.message)
        self.assertNotIn("\x1b", error.message)


class Restarting(unittest.TestCase):
    def test_rows(self):
        runner = Runner()
        result = run("docker.restarting", ctx(runner))
        self.assertEqual([(r["container"], r["state"], r["restarts"], r["exit_code"], r["unhealthy"]) for r in result["rows"]],
                         [("flaky", "restarting", 14, 1, False), ("once", "running", 2, 0, False),
                          ("sick", "running", 0, 0, True)])
        self.assertEqual(result["heading"], ["Docker", "local", "3 containers"])
        self.assertEqual(runner.calls[0], docker.PS_ARGV)
        self.assertEqual(runner.calls[1][:6], docker.INSPECT_PREFIX)
        self.assertEqual(runner.calls[1][6:], ["1" * 64, "2" * 64, "3" * 64, "4" * 64, "5" * 64])
        text = render.render_result(result, render.Style())
        self.assertIn("CONTAINER", text)
        self.assertIn("Restarting (1) 5 seconds ago", text)

    def test_empty(self):
        runner = Runner(ps="restarting_ps_calm.txt", inspect="restarting_inspect_calm.txt")
        result = run("docker.restarting", ctx(runner))
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["empty"], "No container is restarting.")

    def test_container_disappears_between_calls(self):
        runner = Runner()
        inner = runner.__call__

        def gone(argv, timeout=10):
            done = inner(argv, timeout)
            if argv[1] == "inspect":
                return registry.Completed(1, "".join(l + "\n" for l in done.stdout.splitlines()[:1]),
                                          "Error: No such object: " + "4" * 64)
            return done
        result = run("docker.restarting", ctx(gone))
        self.assertEqual([r["container"] for r in result["rows"]], ["flaky", "sick"])

    def test_invalid_ids_are_never_passed_to_inspect(self):
        runner = Runner()
        runner.ps, runner.out["ps"] = "ps_evil.txt", ""
        calls = []

        def run_(argv, timeout=10):
            calls.append(argv)
            if argv[1] == "ps":
                return registry.Completed(0, "--all\tweb\trunning\tUp\n" + "a" * 12 + "\tok\trunning\tUp\n", "")
            return registry.Completed(0, "", "")
        run("docker.restarting", ctx(run_))
        self.assertEqual(calls[1][6:], ["a" * 12])

    def test_failure(self):
        with self.assertRaises(WiError):
            run("docker.restarting", ctx(Runner(fail="daemon_down.txt")))


class Memory(unittest.TestCase):
    def test_sorted_and_parsed(self):
        runner = Runner()
        result = run("docker.memory", ctx(runner))
        self.assertEqual([(r["container"], r["memory_bytes"], r["memory"], r["of_limit"], r["cpu"]) for r in result["rows"]],
                         [("big", int(1.5 * 1024 ** 3), "1.5 GiB", "77.2%", "35.5%"),
                          ("middle", 350_000_000, "333.8 MiB", "17.6%", "1.0%"),
                          ("small", int(12.5 * 1024 ** 2), "12.5 MiB", "0.6%", "0.1%"),
                          ("tiny", 900 * 1024, "900.0 KiB", "0.0%", "0.0%")])
        self.assertEqual(result["rows"][0]["limit_bytes"], int(1.943 * 1024 ** 3))
        self.assertEqual(result["heading"], ["Docker", "local", "4 containers", "by memory"])
        self.assertEqual(runner.calls, [docker.STATS_ARGV])
        self.assertEqual(json.loads(json.dumps(result)), result)

    def test_limit(self):
        result = run("docker.memory", ctx(), limit=2)
        self.assertEqual([r["container"] for r in result["rows"]], ["big", "middle"])
        self.assertEqual(result["heading"][2], "top 2 of 4 containers")
        for bad in (0, 51):
            with self.assertRaises(WiError):
                OPS["docker.memory"].validate({"limit": bad})
        self.assertEqual(OPS["docker.memory"].validate({})["limit"], 10)

    def test_sizes(self):
        self.assertEqual(docker.to_bytes("1KiB"), 1024)
        self.assertEqual(docker.to_bytes("2 kB"), 2000)
        self.assertEqual(docker.to_bytes("3GB"), 3_000_000_000)
        self.assertEqual(docker.to_bytes("0B"), 0)
        self.assertIsNone(docker.to_bytes("--"))
        self.assertIsNone(docker.to_bytes("12 parsecs"))

    def test_empty(self):
        runner = Runner(stats="ports_empty.txt")
        result = run("docker.memory", ctx(runner))
        self.assertEqual(result["empty"], "No container is running.")


class Questions(unittest.TestCase):
    ops = registry.load()

    def match(self, question):
        found, tied = intent.match(intent.normalize(question), self.ops)
        return found, tied

    def test_paraphrases(self):
        cases = {
            "docker.ports": ("show me all the ports in use by docker containers", "docker ports",
                             "which container publishes port 8080", "what ports are docker containers publishing",
                             "udp ports of docker containers", "docker ports on localhost",
                             "list published docker ports", "what ports do my containers expose",
                             "Can you show me the ports used by docker?"),
            "docker.restarting": ("what containers are restarting", "which containers keep restarting",
                                  "which docker containers are crash looping", "are any containers unhealthy",
                                  "what is restarting in docker", "show restarting containers",
                                  "which containers have restarted"),
            "docker.memory": ("which containers are using the most memory", "docker containers memory usage",
                              "what is the memory use of my docker containers", "top 5 containers by memory",
                              "which docker container uses the most ram", "show container memory"),
        }
        for name, questions in cases.items():
            for q in questions:
                found, tied = self.match(q)
                self.assertEqual(found.op.name if found else (tied, None), name, q)

    def test_arguments_from_questions(self):
        args = lambda q: self.match(q)[0].args
        self.assertEqual(args("docker ports on localhost")["scope"], "loopback")
        self.assertEqual(args("udp ports of docker containers")["protocol"], "udp")
        self.assertEqual(args("which container publishes port 8080")["port"], "8080")
        self.assertEqual(args("which container uses 8080")["port"], "8080")
        self.assertEqual(args("docker ports of container web")["container"], "web")
        self.assertEqual(args("top 5 containers by memory")["limit"], "5")
        found = self.match("which container publishes port 8080")[0]
        self.assertEqual(found.op.validate(found.args)["port"], 8080)

    def test_negatives(self):
        for q in ("which process is listening on port 8080", "how much disk space do I have left", "what is using memory",
                  "show me all docker images", "which ports are open", "restart the web container", "docker",
                  "how much memory is free", "what is unhealthy"):
            found, tied = self.match(q)
            self.assertFalse(found and found.op.name.startswith("docker."), q)
            self.assertFalse([m for m in tied if m.op.name.startswith("docker.")], q)


if __name__ == "__main__":
    unittest.main()


class Containers(unittest.TestCase):
    def run_op(self, all_=False):
        calls = []

        def runner(argv, timeout=10):
            calls.append(argv)
            text = (FIXTURES / "containers.txt").read_text()
            if "-a" not in argv:
                text = "\n".join(line for line in text.splitlines() if "\trunning\t" in line) + "\n"
            return registry.Completed(0, text, "")

        op = registry.load()["docker.containers"]
        return op.run(op.validate({"all": all_}), registry.Ctx(env={}, runner=runner)), calls

    def test_running_only_by_default(self):
        result, calls = self.run_op()
        self.assertEqual(result["heading"], ["Docker", "local", "2 running containers"])
        self.assertEqual([(r["container"], r["image"], r["state"]) for r in result["rows"]],
                         [("db", "postgres:17", "running"), ("web", "example/web:1.2", "running")])
        self.assertNotIn("-a", calls[0])
        json.dumps(result)

    def test_all_includes_stopped(self):
        result, calls = self.run_op(True)
        self.assertEqual(result["heading"][2], "3 containers, 2 running")
        self.assertEqual(result["rows"][-1]["state"], "exited")
        self.assertIn("-a", calls[0])

    def test_phrasings(self):
        ops = registry.load()
        cases = {"what containers are up": False, "which containers are running": False, "docker ps": False,
                 "list containers": False, "running containers": False, "show me all containers": True,
                 "what containers are stopped": True}
        for text, everything in cases.items():
            found, tied = intent.match(intent.normalize(text), ops)
            self.assertEqual((found.op.name, found.op.validate(found.args)["all"], tied),
                             ("docker.containers", everything, []), text)
        for text, name in (("what containers are restarting", "docker.restarting"),
                           ("which containers are using the most memory", "docker.memory"),
                           ("show me all the ports in use by docker containers", "docker.ports")):
            self.assertEqual(intent.match(intent.normalize(text), ops)[0].op.name, name, text)
