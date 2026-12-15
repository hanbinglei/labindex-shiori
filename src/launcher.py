"""Windows 入口：按配置复用已有服务，仅停止本次启动的进程。"""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlsplit
from urllib.request import urlopen
import webbrowser

from src.config import AppConfig, instance_key


def ready(url, key, expected=None):
    try:
        with urlopen(url, timeout=1) as response:
            data = json.load(response)
            if expected and (not isinstance(data, dict) or data.get("instance") != expected):
                raise RuntimeError("此端口已有其他版本或工程，请先关闭原 Shiori 窗口和服务。")
            return isinstance(data, dict) and key in data
    except (OSError, ValueError):
        return False


def stop(process):
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=15)


def start(stack, args, root, url, key, env=None, expected=None):
    process = subprocess.Popen(args, cwd=root, env=env)
    stack.callback(stop, process)
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        if ready(url, key, expected):
            return
        time.sleep(0.2)
    raise RuntimeError(f"服务启动失败，请检查端口和上方日志：{url}")


def ensure_search(stack, cfg):
    health = cfg.meilisearch.url + "/health"
    if ready(health, "status"):
        return
    host = urlsplit(cfg.meilisearch.url).hostname
    if host not in {"127.0.0.1", "localhost"}:
        raise RuntimeError(f"请先在配置的主机启动 Meilisearch：{health}")
    executable = Path(cfg.project_root) / "meilisearch.exe"
    if not executable.is_file():
        raise FileNotFoundError(executable)
    env = os.environ.copy()
    if cfg.meilisearch.api_key:
        env["MEILI_MASTER_KEY"] = cfg.meilisearch.api_key
    start(stack, [str(executable), "--http-addr", f"{host}:{cfg.meilisearch.port}",
                  "--no-analytics"], cfg.project_root, health, "status", env)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", nargs="?", choices=["serve", "index", "update"], default="serve")
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    cfg = AppConfig.load()
    status = 0
    if args.action == "update":
        # 两个批处理共用解析后的步骤。单步失败仍处理其他已成功的记录。
        for step in (["relation"], ["classify", "--apply"]):
            if subprocess.call([sys.executable, "-m", "src.main", *step], cwd=cfg.project_root):
                status = 1
        if not cfg.meilisearch.enabled:
            return status
        args.action = "index"
    with ExitStack() as stack:
        try:
            if cfg.meilisearch.enabled:
                ensure_search(stack, cfg)
        except (OSError, RuntimeError) as exc:
            if args.action == "index":
                raise
            print(exc, file=sys.stderr)
            if input("相关检索不可用。继续使用字面检索和资料浏览？[y/N] ").strip().lower() != "y":
                return 1

        if args.action == "index":
            command = [sys.executable, "-m", "src.main", "index"]
            if args.full:
                command.append("--full")
            return subprocess.call(command, cwd=cfg.project_root) or status

        url = "http://127.0.0.1:5000"
        health = url + "/api/config"
        if not ready(health, "topics", instance_key(cfg)):
            start(stack, [sys.executable, "-m", "src.main", "serve"],
                  cfg.project_root, health, "topics", expected=instance_key(cfg))
        webbrowser.open(url)
        while input("输入 0 退出 Shiori：").strip() != "0":
            pass
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (EOFError, KeyboardInterrupt):
        raise SystemExit(0)
    except (OSError, RuntimeError, ValueError) as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(1)
