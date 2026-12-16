"""Content Studio command line.

  content-studio                 start the agent and open the app window
  content-studio scan PATH       add a folder as a source and scan it (read-only)
  content-studio demo            render the built-in pipeline demo
  content-studio render RECIPE   render a recipe JSON file and export the Resolve project
  content-studio mcp-config      print the entry that connects Claude to the toolbox
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import webbrowser
from pathlib import Path

from .config import get_settings

HOST, PORT = "127.0.0.1", 8765


def _serve(open_window: bool) -> None:
    import uvicorn

    from .api import create_app

    app = create_app(get_settings())
    url = f"http://{HOST}:{PORT}/"
    if not open_window:
        uvicorn.run(app, host=HOST, port=PORT, log_level="warning")
        return
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=PORT, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    try:
        import webview  # pywebview: native desktop window

        webview.create_window("Content Studio", url, width=1440, height=900, min_size=(1000, 650))
        webview.start()
    except ImportError:
        print(f"Content Studio is running at {url} (close this window to stop)")
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    server.should_exit = True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="content-studio", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="start the agent")
    s.add_argument("--no-window", action="store_true", help="API/browser only, no app window")
    sc = sub.add_parser("scan", help="add and scan a folder (never modifies it)")
    sc.add_argument("path")
    sc.add_argument("--label")
    sc.add_argument("--no-cloud-ai", action="store_true", help="never send anything from this folder to cloud AI")
    d = sub.add_parser("demo", help="render the pipeline demo")
    d.add_argument("--encoder", default="auto", help="auto | libx264 | h264_nvenc")
    mc = sub.add_parser("mcp-config", help="print the Claude Desktop / Claude Code config entry for the toolbox")
    mc.add_argument("--export-dir", default="", help="where finished MP4s are copied (e.g. the X10 drive)")
    mc.add_argument("--backup-dir", default="", help="second copy of finished MP4s (e.g. Dropbox\\Finished)")
    r = sub.add_parser("render", help="render a recipe JSON")
    r.add_argument("recipe")
    r.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    settings = get_settings()
    if sys.stdout is None or sys.stderr is None:
        # Started with pythonw.exe (no console): send output to a log file instead.
        log = open(settings.home / "content-studio.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log

    if args.cmd in (None, "serve"):
        _serve(open_window=not getattr(args, "no_window", False))
    elif args.cmd == "scan":
        from . import db, scanner
        conn = db.connect(settings.db_path)
        sid = scanner.add_source(conn, args.path, args.label, allow_cloud_ai=not args.no_cloud_ai)

        def progress(res, path):
            if res.seen % 25 == 0:
                print(f"  {res.seen} files ({res.cloud_only} cloud-only)...", flush=True)
        res = scanner.scan_source(conn, settings, sid, progress=progress)
        print(json.dumps(res.__dict__, indent=2))
    elif args.cmd == "demo":
        from .demo import run_demo
        print(json.dumps(run_demo(settings.home / "demo", encoder=args.encoder), indent=2))
    elif args.cmd == "mcp-config":
        env = {"PYTHONUTF8": "1"}
        if args.export_dir:
            env["CS_EXPORT_DIR"] = args.export_dir
        if args.backup_dir:
            env["CS_BACKUP_DIR"] = args.backup_dir
        entry = {"content-studio": {"command": sys.executable, "args": ["-m", "studio.mcp_server"],
                                    "cwd": str(Path(__file__).resolve().parent.parent), "env": env}}
        print(json.dumps({"mcpServers": entry}, indent=2))
    elif args.cmd == "render":
        from .edit.export_otio import export_project
        from .edit.recipe import EditRecipe
        from .edit.render_ffmpeg import render
        recipe = EditRecipe.model_validate_json(Path(args.recipe).read_text(encoding="utf-8"))
        out = Path(args.out) if args.out else settings.renders_dir
        res = render(recipe, out)
        files = export_project(recipe, out)
        print(json.dumps({"renders": [str(x.output) for x in res], "project": {k: str(v) for k, v in files.items()}}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
