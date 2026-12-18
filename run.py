"""Cross-platform equivalent of the Makefile. Run from the project root."""
import argparse
import os
import secrets
import subprocess
from pathlib import Path
from uuid import uuid4


def init():
    env = Path(".env")
    if not env.exists():
        lines = Path(".env.example").read_text(encoding="utf-8").splitlines()
        with env.open("x", encoding="utf-8") as file:
            for line in lines:
                if line.startswith(("TOKEN_", "INTERNAL_KEY=", "DB_PASSWORD=")):
                    line = line.split("=")[0] + "=" + secrets.token_hex(24)
                print(line, file=file)
        print("Создан локальный .env. Не публикуйте его.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices="init up down clean seed health test eval load switch rebuild demo rollout benchmark".split())
    parser.add_argument("--config", choices=["baseline", "candidate"])
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--suite", choices=["all", "dev", "eval", "extra"], default="all")
    parser.add_argument("--mock", action="store_true")
    args = parser.parse_args()
    action = args.action
    if action == "benchmark" and args.mock:
        parser.error("benchmark вызывает внешний API. Для имитатора используйте eval --mock и load --mock.")
    init()
    env = dict(os.environ)
    if args.config:
        env["AGENT_CONFIG"] = args.config

    def compose(*parts):
        subprocess.run(["docker", "compose", *parts], env=env, check=True)

    def app(*parts, isolated=False):
        extra = ["-e", "ENABLE_TEST_SPACES=1"] if isolated else []
        if args.mock or action in ("test", "demo"):
            extra.extend(["-e", "LLM_PROVIDER=mock", "-e", "DEEPSEEK_API_KEY=", "-e", "GIGACHAT_CREDENTIALS="])
        if action == "demo":
            extra.extend(["-e", "EXPORT_DEMO=1"])
        compose("exec", "-T", *extra, "app", "python", *parts)

    if action == "up":
        compose("up", "-d", "--build", "--wait")
    elif action == "benchmark":
        compose("up", "-d", "--build", "--wait")
        compose("exec", "-T", "-e", "ENABLE_TEST_SPACES=1", "-e", "LLM_PROVIDER=mock",
                "-e", "DEEPSEEK_API_KEY=", "-e", "GIGACHAT_CREDENTIALS=", "app", "python", "-m", "pytest", "-q")
        app("-m", "tools.benchmark", isolated=True)
    elif action == "rollout":
        session = "rollout_" + uuid4().hex
        saved = env.copy()
        try:
            for position, variant in enumerate(("baseline", "candidate", "baseline")):
                env.update(AGENT_CONFIG=variant, LLM_PROVIDER="mock", DEEPSEEK_API_KEY="", GIGACHAT_CREDENTIALS="")
                compose("up", "-d", "--no-deps", "--force-recreate", "--wait", "app")
                app("-m", "tools.rollout", session, variant, str(position))
        finally:
            env = saved
            compose("up", "-d", "--no-deps", "--wait", "app")
    elif action == "switch":
        if not args.config:
            parser.error("switch требует --config")
        compose("up", "-d", "--no-deps", "--force-recreate", "--wait", "app")
    elif action in ("down", "clean"):
        compose("down", *(["-v"] if action == "clean" else []))
    elif action == "seed":
        compose("exec", "-T", "domain", "python", "-m", "domain.main")
        app("-m", "app.db.seed")
    elif action == "health":
        app("-c", "import httpx; r=httpx.get('http://127.0.0.1:8000/health',timeout=12); print(r.text); r.raise_for_status()")
    elif action == "rebuild":
        app("-m", "tools.rebuild")
    elif action in ("test", "demo"):
        app("tools/validate_data.py")
        targets = [] if action == "test" else ["-s", "tests/test_rag.py::test_document_update", "tests/test_demo.py"]
        app("-m", "pytest", "-q", *targets, isolated=True)
    elif action in ("eval", "load"):
        options = ["--config", args.config or "baseline"]
        options += ["--suite", args.suite] if action == "eval" else ["--concurrency", str(args.concurrency)]
        app("-m", "experiments." + action, *options, *(["--mock"] if args.mock else []), isolated=True)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as err:
        raise SystemExit(err.returncode)
