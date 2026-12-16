import argparse
import secrets
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory

from .common import load


def demo(port):
    import uvicorn

    from .server import create_app
    from .worker import serve

    url = f"http://127.0.0.1:{port}"
    with TemporaryDirectory(prefix="allmachine-") as tmp:
        root = Path(tmp) / "projects"
        tasks = {}
        for project in ("Ridgeline", "Field Notes", "Website"):
            path = root / project
            path.mkdir(parents=True)
            (path / "sample.txt").write_text(f"Hello from {project}!\n")
            tasks[project] = {
                "Build": [
                    sys.executable,
                    "-I",
                    str(Path(__file__).with_name("sample.py")),
                    "build",
                ],
                "Test": [
                    sys.executable,
                    "-I",
                    str(Path(__file__).with_name("sample.py")),
                    "test",
                ],
            }
        machines = {
            i: dict(name=name, token=secrets.token_urlsafe(36))
            for i, name in (("desktop", "Main desktop"), ("vm", "Docker VM"))
        }
        app = create_app(
            dict(url=url, key=secrets.token_urlsafe(36), machines=machines),
            Path(tmp) / "queue.db",
            demo=True,
        )
        server = uvicorn.Server(
            uvicorn.Config(
                app, host="127.0.0.1", port=port, access_log=False, proxy_headers=False
            )
        )
        stop = threading.Event()

        def start_workers():
            while not server.started:
                if stop.wait(0.05):
                    return
            for name, m in machines.items():
                worker = dict(
                    url=url, machine=name, token=m["token"], root=str(root), tasks=tasks
                )
                threading.Thread(
                    target=serve,
                    args=(worker,),
                    kwargs=dict(demo=True, stop=stop),
                    daemon=True,
                ).start()
            print(f"Local sample projects only · open {url}", flush=True)

        threading.Thread(target=start_workers, daemon=True).start()
        try:
            server.run()
        finally:
            stop.set()


def main():
    parser = argparse.ArgumentParser(description="Allmachine")
    sub = parser.add_subparsers(dest="role", required=True)
    example = sub.add_parser("demo")
    example.add_argument("--port", type=int, default=8790)
    for name in ("server", "worker", "client"):
        p = sub.add_parser(name)
        p.add_argument("config", type=Path)
        if name == "server":
            p.add_argument("--bind", default="127.0.0.1")
            p.add_argument("--port", type=int, default=8790)
            p.add_argument("--db", default="jobs.sqlite")
    opts = parser.parse_args()
    if opts.role == "demo":
        return demo(opts.port)
    config = load(opts.config)
    if opts.role == "server":
        import uvicorn

        from .server import create_app

        uvicorn.run(
            create_app(config, opts.db),
            host=opts.bind,
            port=opts.port,
            proxy_headers=False,
            access_log=False,
        )
    elif opts.role == "worker":
        from .worker import serve

        serve(config)
    else:
        from .client import launch

        launch(config)


if __name__ == "__main__":
    main()
