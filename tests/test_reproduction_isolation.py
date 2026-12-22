"""Verify configuration isolation and log redaction with an offline Codex stub."""

import hashlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ("env/Dockerfile", "env/README.md", "src/main.py", "results/scores")
FAKE_CODEX = r'''
import json, os, sys, time, tomllib
from pathlib import Path
try:
    from dotenv import find_dotenv, load_dotenv
except ModuleNotFoundError:
    find_dotenv = load_dotenv = None

work = Path.cwd()
env = os.environ
assert sys.stdin.read().strip() and "exec" in sys.argv
assert "PERSONAL_SETTING" not in env and "OPENAI_API_KEY" not in env
assert (work / ".env").is_file() and (work / ".env").read_bytes() == b""
assert not any((p / ".env").is_file() for p in work.parents)
if find_dotenv is not None:
    assert Path(find_dotenv(usecwd=True)) == work / ".env"
    load_dotenv(find_dotenv(usecwd=True))
assert "PARENT_SETTING" not in env
dirs = [Path(env[k]) for k in ("HOME", "CODEX_HOME", "TMPDIR", "XDG_CONFIG_HOME",
        "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR")]
assert len(set(dirs)) == len(dirs)
assert all(p.is_dir() for p in dirs)
auth = dirs[1] / "auth.json"
assert all(f == auth for p in dirs for f in p.iterdir())
assert {"--ignore-user-config", "--ignore-rules", "--no-daemon"} <= set(sys.argv)
cfg = tomllib.loads("\n".join(sys.argv[i+1] for i, arg in enumerate(sys.argv) if arg == "-c"))
assert not cfg["mcp_servers"] and not cfg["features"]["plugins"] and not cfg["features"]["hooks"]
assert not cfg["skills"]["include_instructions"]
# A parent repository must not change the working directory's project scope.
root = Path(__file__).parents[3] / "BigData"
assert (root / "AGENTS.md").is_file()
assert all(not p.is_relative_to(root) for p in dirs)
markers = cfg.get("project_root_markers", [".git"])
project = next((p for p in work.parents if any((p / m).exists() for m in markers)), work)
assert project == work and cfg["project_doc_max_bytes"] == 0
if "offline-model" in sys.argv:
    assert sys.argv[sys.argv.index("--model") + 1] == "offline-model"
    assert cfg["model_reasoning_effort"] == "medium"
    assert env["DOCKER_HOST"] == "unix:///test/docker.sock"
    if Path("task.md").exists() and not Path("submission").exists():
        assert env["EXPERIMENT_API_BASE_URL"] == "http://127.0.0.1:18080/v1"
        assert env["EXPERIMENT_MODEL"] == "chat"
        assert env["EXPERIMENT_API_KEY"] == "synthetic-experiment-key"
        assert cfg["sandbox_workspace_write"]["network_access"]
        print(env["EXPERIMENT_API_KEY"], file=sys.stderr)
    else:
        assert not any(k.startswith("EXPERIMENT_") for k in env)
        assert not cfg.get("sandbox_workspace_write", {}).get("network_access")
if Path("task.md").exists() or "timeout" in sys.argv:
    assert not auth.exists()
    secret = env["CODEX_API_KEY"]
    assert secret == "synthetic-api-key"
    if Path("task.md").exists():
        provider = cfg["model_providers"][cfg["model_provider"]]
        assert provider["base_url"] == "https://example.invalid/v1"
        assert env[provider["env_key"]] == secret
else:
    assert "CODEX_API_KEY" not in env
    assert not auth.is_symlink() and auth.stat().st_mode & 0o777 == 0o600
    secret = json.loads(auth.read_text())["tokens"]["access_token"]
    assert secret == "synthetic-login-token"
assert secret not in " ".join(sys.argv)
Path("session-dirs.json").write_text(json.dumps(list(map(str, dirs))))
print(json.dumps({"source": str(work / "paper.pdf"), "home": env["HOME"], "message": secret}), flush=True)
print("diagnostic", secret, file=sys.stderr, flush=True)
if "timeout" in sys.argv:
    time.sleep(10)
if Path("submission").is_dir():
    assert Path("task.md").is_file() and Path("task_derive.md").is_file()
    assert Path("host_checks/docker_build.json").is_file()
    assert Path("host_checks/docker_build.log").is_file()
    assert Path("host_checks/offline_check.json").is_file()
    assert Path("host_checks/offline_check.log").is_file()
    assert not list(Path("submission").rglob("judge.md"))
    assert not list(Path("submission").rglob(".env"))
    assert not Path("judge.md").exists()
    if "tamper-submission" in sys.argv:
        Path("submission/tampered.txt").write_text("bad")
    Path("judge.md").write_text("independent judge report")
elif Path("task.md").exists():
    assert not Path("task_derive.md").exists()
    for name in OUTPUTS:
        Path(name).write_text("result")
    if "edit" in sys.argv:
        Path("task.md").write_text("changed")
else:
    Path("task.md").write_text("task")
    Path("task_derive.md").write_text("derivation")
'''


class ReproductionIsolation(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        home, codex_home = base / "host", base / "personal-codex"
        for directory in (home / ".codex", home / ".agents", codex_home):
            (directory / "skills/private").mkdir(parents=True)
            (directory / "skills/private/SKILL.md").write_text("personal")
            (directory / "AGENTS.md").write_text("personal")
            (directory / "config.toml").write_text('[mcp_servers.personal]\ncommand="private"')
        self.auth = codex_home / "auth.json"
        self.auth.write_text('{"tokens":{"access_token":"synthetic-login-token"}}')
        self.env = {"PATH": os.environ["PATH"], "HOME": str(home), "CODEX_HOME": str(codex_home),
                    "XDG_CONFIG_HOME": str(home), "PERSONAL_SETTING": "private", "PYTHONDONTWRITEBYTECODE": "1"}
        self.home = home
        self.codex = home / ".local/bin/codex"
        self.codex.parent.mkdir(parents=True, exist_ok=True)
        self.codex.write_text(f"#!{sys.executable}\nOUTPUTS = {OUTPUTS!r}\n" + FAKE_CODEX)
        self.codex.chmod(0o700)
        repo = base / "BigData"
        (repo / ".git").mkdir(parents=True)
        (repo / "AGENTS.md").write_text("repository instructions")
        self.paper = repo / "reproduction/paper-21"
        self.paper.mkdir(parents=True)
        (self.paper / "paper.pdf").write_bytes(b"%PDF-1.7")
        (self.paper / "paper.json").write_text('{"title":"Offline"}')

    def cli(self, module, *args, status=0):
        result = subprocess.run([sys.executable, "-m", "scripts.reproduction." + module, "21",
                                 "--output", self.paper.parent, "--codex", self.codex, *args],
                                cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=8, check=False)
        secrets = rb"synthetic-(login-token|api-key|experiment-key)"
        self.assertNotRegex((result.stdout + result.stderr).encode(), secrets)
        for path in self.paper.rglob("*"):
            self.assertNotEqual(path.name, "auth.json")
            if path.is_file():
                self.assertNotRegex(path.read_bytes(), secrets)
        self.assertEqual(result.returncode, status, result.stderr)
        return result

    def check_run(self, lane, runs_dir="runs"):
        run, = (self.paper / lane / runs_dir).glob("run-*")
        event = json.loads((run / "trace.jsonl").read_text())
        dirs = json.loads((run / "work/session-dirs.json").read_text())
        record_text = (run / "run.json").read_text()
        record = json.loads(record_text)
        self.assertEqual(record["command"][0], "~/.local/bin/codex")
        self.assertNotIn(str(self.home), record_text)
        self.assertEqual(event["source"], "./paper.pdf")
        self.assertNotIn(dirs[0], event["home"])
        self.assertEqual((run / "work/.env").read_bytes(), b"")
        self.assertTrue(all(not Path(p).exists() for p in dirs))
        self.assertIn("diagnostic", (run / "stderr.log").read_text())
        return run, record, dirs

    def test_design_approve_reproduce_and_reuse(self):
        self.cli("design_tasks")
        design, record, first = self.check_run("task_design")
        self.assertEqual((design / "work/task.md").read_text(), "task")
        self.assertIn("REPRODUCTION_DRAFT", (self.paper / "task.md").read_text())
        self.cli("design_tasks", "--approve")
        hashes = {name: hashlib.sha256((self.paper / name).read_bytes()).hexdigest()
                  for name in ("task.md", "task_derive.md", "paper.pdf")}
        self.assertEqual(record["input_sha256"], {"paper.pdf": hashes["paper.pdf"]})
        self.assertEqual(json.loads((self.paper / "task_approval.json").read_text())["sha256"], hashes)
        self.env.update(OPENAI_API_KEY="synthetic-api-key", OPENAI_BASE_URL="https://example.invalid/v1")
        self.cli("run_agent")
        run, record, second = self.check_run("reproduction_agent")
        self.assertTrue(set(first).isdisjoint(second))
        self.assertEqual(record["input_sha256"], hashes)
        self.assertFalse((run / "work/task_derive.md").exists())
        self.assertNotIn("task_derive.md", (run / "prompt.md").read_text())
        lane = self.paper / "reproduction_agent"
        for name in OUTPUTS:
            self.assertEqual((lane / name).read_bytes(), (run / "work" / name).read_bytes())
        self.assertFalse((lane / "judge.md").exists())
        self.assertFalse((run / "work/judge.md").exists())
        self.assertFalse((lane / ".env").exists())
        self.assertEqual((lane / "trace.jsonl").read_bytes(), (run / "trace.jsonl").read_bytes())
        self.assertIn("跳过已有复现", self.cli("run_agent").stdout)
        self.assertNotEqual(self.cli("run_agent", "--force", "--replace", status=2).returncode, 0)
        self.assertIn("改动了已定稿", self.cli("run_agent", "--force", "--model", "edit", status=1).stderr)
        (self.paper / "task.md").write_text("changed")
        self.assertIn("自定稿后已变动", self.cli("run_agent", status=1).stderr)

    def test_dotenv_and_offline_judging_for_both_routes(self):
        (self.paper.parents[1] / ".env").write_text("PARENT_SETTING=private\n")
        self.env.update(DOCKER_HOST="unix:///test/docker.sock",
                        EXPERIMENT_API_BASE_URL="http://127.0.0.1:18080/v1",
                        EXPERIMENT_API_KEY="synthetic-experiment-key", EXPERIMENT_MODEL="chat")
        options = ("--model", "offline-model", "--effort", "medium")
        self.cli("design_tasks", *options)
        self.cli("design_tasks", "--approve")
        self.env.update(OPENAI_API_KEY="synthetic-api-key", OPENAI_BASE_URL="https://example.invalid/v1")
        self.cli("run_agent", *options)
        _, record, dirs = self.check_run("reproduction_agent")
        human = self.paper / "reproduction_human"
        for rel in (*OUTPUTS, "trace.md"):
            path = human / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("human")
        for route, trace in (("agent", "trace.jsonl"), ("human", "trace.md")):
            lane = self.paper / f"reproduction_{route}"
            (lane / "judge.md").write_text("earlier report")
            (lane / "results/judge.md").write_text("earlier copy")
            self.cli("judge", "--route", route, "--skip-docker-check", *options)
            run, judged, isolated = self.check_run(lane.name, "judge_runs")
            self.assertTrue(set(dirs).isdisjoint(isolated))
            dirs.extend(isolated)
            self.assertEqual(judged["input_sha256"], record["input_sha256"])
            self.assertIn("offline-model", judged["command"])
            self.assertIn('model_reasoning_effort="medium"', judged["command"])
            self.assertEqual({p.name for p in (run / "work/submission").iterdir()},
                             {"env", "src", "results", trace})
            self.assertEqual(json.loads((run / "work/host_checks/docker_build.json").read_text())["status"], "skipped")
            self.assertTrue((run / "work/task_derive.md").is_file())
            self.assertEqual((run / "previous_judge.md").read_text(), "earlier report")
            self.assertEqual((lane / "judge.md").read_text(), "independent judge report")
            self.assertFalse((lane / ".env").exists())
        self.assertIn("跳过已有复现", self.cli("run_agent", *options).stdout)
        self.assertIn("改动了被测提交",
                      self.cli("judge", "--route", "agent", "--skip-docker-check",
                               "--model", "tamper-submission", status=1).stderr)
        self.assertFalse((self.paper / ".env").exists())

    def test_existing_delivery_without_run_record(self):
        lane = self.paper / "reproduction_agent"
        for rel in OUTPUTS:
            path = lane / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("existing")
        for name in ("trace.jsonl", "judge.md"):
            (lane / name).write_text("existing")
            self.assertIn("跳过已有复现", self.cli("run_agent").stdout)
        self.assertFalse((lane / "runs").exists())

    def test_api_timeout_retains_redacted_logs(self):
        self.auth.unlink()
        self.env["CODEX_API_KEY"] = "synthetic-api-key"
        self.cli("design_tasks", "--model", "timeout", "--timeout", "3", status=1)
        _, record, _ = self.check_run("task_design")
        self.assertEqual(record["status"], "timed_out")

    def test_rejects_credentials_in_endpoint(self):
        self.env.update(CODEX_API_KEY="synthetic-api-key",
                        CODEX_BASE_URL="https://user:synthetic-api-key@example.invalid/v1")
        self.assertIn("认证信息", self.cli("design_tasks", status=1).stderr)

    def test_host_docker_check_records_build_and_cleans_tag(self):
        bin_dir = Path(self.home).parent / "fakebin"
        bin_dir.mkdir()
        log_file = bin_dir / "docker_calls.log"
        fake_docker = bin_dir / "docker"
        fake_docker.write_text(
            f"#!{sys.executable}\n"
            "import sys, pathlib\n"
            f"log = pathlib.Path({str(log_file)!r})\n"
            "with log.open('a') as f: f.write(' '.join(sys.argv[1:]) + '\\n')\n"
            "print('Successfully built fake-image')\n"
        )
        fake_docker.chmod(0o700)
        self.env["PATH"] = f"{bin_dir}:{self.env['PATH']}"
        self.cli("design_tasks")
        self.cli("design_tasks", "--approve")
        self.env.update(OPENAI_API_KEY="synthetic-api-key", OPENAI_BASE_URL="https://example.invalid/v1")
        self.cli("run_agent")
        self.cli("judge", "--route", "agent")
        run, _, _ = self.check_run("reproduction_agent", "judge_runs")
        check = json.loads((run / "work/host_checks/docker_build.json").read_text())
        self.assertEqual(check["status"], "passed")
        self.assertEqual(check["return_code"], 0)
        self.assertIn("Successfully built fake-image", (run / "work/host_checks/docker_build.log").read_text())
        calls = log_file.read_text().splitlines()
        self.assertTrue(any(c.startswith("build -f env/Dockerfile -t bigdata-judge-") for c in calls))
        self.assertTrue(any(c.startswith("rmi -f bigdata-judge-") for c in calls))
        offline = json.loads((run / "work/host_checks/offline_check.json").read_text())
        self.assertEqual(offline["status"], "not_provided")

    def test_host_offline_check_runs_in_isolated_container_and_replace_archives_old_delivery(self):
        bin_dir = Path(self.home).parent / "fakebin_offline"
        bin_dir.mkdir()
        log_file = bin_dir / "docker_calls.log"
        fake_docker = bin_dir / "docker"
        fake_docker.write_text(
            f"#!{sys.executable}\n"
            "import sys, pathlib\n"
            f"log = pathlib.Path({str(log_file)!r})\n"
            "with log.open('a') as f: f.write(' '.join(sys.argv[1:]) + '\\n')\n"
            "if sys.argv[1] == 'run':\n"
            "    print('OFFLINE_REPLAY_OK')\n"
            "else:\n"
            "    print('Successfully built fake-image')\n"
        )
        fake_docker.chmod(0o700)
        self.env["PATH"] = f"{bin_dir}:{self.env['PATH']}"
        self.cli("design_tasks")
        self.cli("design_tasks", "--approve")
        self.env.update(OPENAI_API_KEY="synthetic-api-key", OPENAI_BASE_URL="https://example.invalid/v1")
        self.cli("run_agent")
        lane = self.paper / "reproduction_agent"
        (lane / "judge.md").write_text("old judge")
        (lane / "src/marker.txt").write_text("old marker")
        self.cli("run_agent", "--replace")
        self.assertFalse((lane / "judge.md").exists())
        self.assertFalse((lane / "src/marker.txt").exists())
        archived = list((lane / "archived").glob("archive-*"))
        self.assertEqual(len(archived), 1)
        self.assertTrue((archived[0] / "judge.md").is_file())
        self.assertTrue((archived[0] / "src/marker.txt").is_file())
        (lane / "env/offline_check.sh").write_text("echo ok\n")
        self.cli("judge", "--route", "agent")
        run, _, _ = self.check_run("reproduction_agent", "judge_runs")
        offline = json.loads((run / "work/host_checks/offline_check.json").read_text())
        self.assertEqual(offline["status"], "passed")
        self.assertIn("OFFLINE_REPLAY_OK", (run / "work/host_checks/offline_check.log").read_text())
        calls = log_file.read_text().splitlines()
        self.assertTrue(any("--network none --entrypoint sh" in c for c in calls))
        self.assertEqual(calls[-1].split()[:2], ["rmi", "-f"])

    def test_host_docker_check_aborts_when_daemon_unavailable(self):
        bin_dir = Path(self.home).parent / "fakebin_down"
        bin_dir.mkdir()
        fake_docker = bin_dir / "docker"
        fake_docker.write_text(
            f"#!{sys.executable}\n"
            "import sys\n"
            "print('ERROR: failed to connect to the docker API at unix:///tmp/docker.sock', file=sys.stderr)\n"
            "sys.exit(1)\n"
        )
        fake_docker.chmod(0o700)
        self.env["PATH"] = f"{bin_dir}:{self.env['PATH']}"
        self.cli("design_tasks")
        self.cli("design_tasks", "--approve")
        self.env.update(OPENAI_API_KEY="synthetic-api-key", OPENAI_BASE_URL="https://example.invalid/v1")
        self.cli("run_agent")
        res = self.cli("judge", "--route", "agent", status=1)
        self.assertIn("Docker 守护进程未运行", res.stderr)
