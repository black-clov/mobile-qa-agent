"""Command line interface: `mqa ...`."""
from __future__ import annotations

import logging
import sys
import time
from pathlib import Path
from typing import Optional

import typer

from .config import ConfigError, load_settings
from .device import AdbError, Device, list_devices, pick_serial

app = typer.Typer(add_completion=False, help="AI mobile QA agent: plain-English tests on Android devices.")


def _fail(msg: str, code: int = 2) -> None:
    typer.secho(f"Error: {msg}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code)


@app.callback()
def main(verbose: bool = typer.Option(False, "--verbose", "-v", help="Show LLM token usage and debug logs.")) -> None:
    logging.basicConfig(level=logging.INFO if verbose else logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass


@app.command("device-check")
def device_check(serial: Optional[str] = typer.Option(None, help="Device serial (default: DEVICE_SERIAL or the only device).")) -> None:
    """List devices, print the screen size and save a screenshot to runs/check.png."""
    try:
        settings = load_settings()
        devices = list_devices()
        typer.echo("Devices:" if devices else "No devices found.")
        for s, state in devices:
            typer.echo(f"  {s}\t{state}")
        dev = Device(pick_serial(serial or settings.device_serial))
        w, h = dev.screen_size()
        typer.echo(f"Using {dev.serial}: screen {w}x{h}")
        out = Path("runs") / "check.png"
        out.parent.mkdir(exist_ok=True)
        out.write_bytes(dev.screenshot())
        typer.secho(f"Screenshot saved to {out}", fg=typer.colors.GREEN)
    except (AdbError, ConfigError) as e:
        _fail(str(e))


@app.command("screen")
def screen_cmd(serial: Optional[str] = typer.Option(None, help="Device serial.")) -> None:
    """Print the compact element list the LLM sees for the current screen."""
    from .agent import observe

    try:
        settings = load_settings()
        dev = Device(pick_serial(serial or settings.device_serial))
        scr = observe(dev)
        typer.echo(f"Screen {scr.size[0]}x{scr.size[1]}, LLM image scale {scr.scale:.3f}, {len(scr.elements)} elements\n")
        typer.echo(scr.elements_text())
    except (AdbError, ConfigError) as e:
        _fail(str(e))


@app.command("llm-check")
def llm_check(
    image: Optional[Path] = typer.Option(None, help="PNG to send (default: a live screenshot from the device)."),
    goal: str = typer.Option("Describe what to tap to open the app's settings.", help="Goal to send."),
) -> None:
    """Send one screenshot to the LLM and print the Action it returns."""
    from .llm import LLMClient, make_provider
    from .screen import build_screen

    try:
        settings = load_settings(require=("LLM_PROVIDER", "LLM_API_KEY", "LLM_MODEL"))
        if image:
            scr = build_screen(image.read_bytes(), None)
        else:
            from .agent import observe
            scr = observe(Device(pick_serial(settings.device_serial)))
        decision = LLMClient(make_provider(settings)).decide_next_action(goal, [], scr.llm_png, scr.elements_text())
        typer.echo(decision.action.model_dump_json(indent=2, exclude_none=True))
        u = decision.usage
        typer.echo(f"\nTokens: {u.input_tokens} in / {u.output_tokens} out, est. ${u.cost_usd:.4f}")
    except (AdbError, ConfigError) as e:
        _fail(str(e))
    except Exception as e:  # provider errors (auth, network) are shown plainly
        _fail(f"{type(e).__name__}: {e}")


@app.command("run")
def run_cmd(
    target: Path = typer.Argument(..., help="A test YAML file or a folder of them."),
    max_minutes: int = typer.Option(15, "--max-minutes", help="Cloud safety limit: stop the Genymotion device after N minutes."),
    no_replay: bool = typer.Option(False, "--no-replay", help="Ignore replay scripts; always use the AI."),
    device_mode: Optional[str] = typer.Option(None, "--device-mode", help="Override DEVICE_MODE (local|genymotion)."),
    live: bool = typer.Option(False, "--live", help="Open a live web page: device screen, steps, AI reasoning, results."),
    live_port: int = typer.Option(8765, "--live-port", help="Port for the --live page."),
    live_interval: float = typer.Option(1.0, "--live-interval",
                                        help="Seconds between live screen frames (raise it for cloud devices on slow links)."),
    live_host: str = typer.Option("127.0.0.1", "--live-host",
                                  help="Interface for the --live page. 0.0.0.0 shares it on your network (no login!)."),
) -> None:
    """Run tests, print a summary table and write runs/<...>/report.html. Exit code 1 if any test fails."""
    from .models import discover_tests
    from .runner import RUNS_DIR, run_tests

    try:
        settings = load_settings(require=("LLM_PROVIDER", "LLM_API_KEY", "LLM_MODEL"))
        if device_mode:
            settings.device_mode = device_mode.lower()  # type: ignore[assignment]
        tests = discover_tests(target)
    except (ConfigError, FileNotFoundError, ValueError) as e:
        _fail(str(e))
        return
    if not tests:
        _fail(f"No .yaml tests found in {target}")

    def on_step(s) -> None:
        tag = "R" if s.mode == "replay" else "AI"
        typer.echo(f"  {s.n:>2} [{tag:>2}] {s.description[:110]}")

    monitor = None
    if live:
        import webbrowser

        from .live import LiveMonitor

        monitor = LiveMonitor(host=live_host, port=live_port, runs_dir=RUNS_DIR, frame_interval=max(0.5, live_interval))
        try:
            url = monitor.start()
        except OSError as e:
            _fail(f"Could not start the live page on port {live_port}: {e}. Try --live-port <other port>.")
            return
        typer.secho(f"Live page: {url}", fg=typer.colors.CYAN, bold=True)
        webbrowser.open(url)

    try:
        results = run_tests(tests, settings, max_minutes=max_minutes, use_replay=not no_replay, on_step=on_step,
                            live=monitor, target=str(target))
    except KeyboardInterrupt:
        if monitor:
            monitor.stop()
        _fail("Interrupted.", 130)
        return
    except Exception as e:
        if monitor:
            monitor.stop()
        _fail(f"{type(e).__name__}: {e}")
        return

    typer.echo("\n" + "=" * 96)
    typer.echo(f"{'TEST':<28} {'STATUS':<8} {'STEPS':>5} {'REPLAY':>6} {'TIME':>7} {'TOKENS':>9} {'COST':>8}  REPORT")
    typer.echo("-" * 96)
    colors = {"passed": typer.colors.GREEN, "failed": typer.colors.RED, "error": typer.colors.YELLOW}
    for r in results:
        report = str(Path(r.run_dir) / "report.html") if r.run_dir else "-"
        line = (f"{r.name[:28]:<28} {r.status.upper():<8} {len(r.steps):>5} {r.replayed_steps:>6} "
                f"{r.duration_s:>6.1f}s {r.total_tokens:>9,} ${r.cost_usd:>7.4f}  {report}")
        typer.secho(line, fg=colors[r.status])
        if r.status != "passed":
            typer.echo(f"{'':<4}-> {r.verdict}")
    typer.echo("=" * 96)
    total_cost = sum(r.cost_usd for r in results)
    passed = sum(r.status == "passed" for r in results)
    typer.echo(f"{passed}/{len(results)} passed, est. LLM cost ${total_cost:.4f}")
    if monitor:
        typer.secho(f"Live page still open at {monitor.url} (results and reports). Press Ctrl+C to close it.",
                    fg=typer.colors.CYAN)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            monitor.stop()
    if passed != len(results):
        raise typer.Exit(1)


@app.command("dashboard")
def dashboard_cmd(
    port: int = typer.Option(8000, "--port", help="Port for the dashboard."),
    host: str = typer.Option("127.0.0.1", "--host", help="Interface. Keep 127.0.0.1: the dashboard has no login."),
    data: Path = typer.Option(Path("mqa_data"), "--data", help="Folder for the database and uploaded APKs."),
    no_browser: bool = typer.Option(False, "--no-browser", help="Do not open the browser."),
) -> None:
    """Web dashboard: projects, APK uploads, test cases, suites, one-click runs with live view and history."""
    try:
        import uvicorn

        from .dashboard.app import create_app
    except ImportError:
        _fail('The dashboard needs extra packages: pip install -e ".[dashboard]"')
        return
    url = f"http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:{port}/"
    typer.secho(f"mqa dashboard: {url}  (data in {data.resolve()}; Ctrl+C to stop)", fg=typer.colors.CYAN, bold=True)
    if not no_browser:
        import threading
        import webbrowser

        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(data_dir=data), host=host, port=port, log_level="warning")


@app.command("cloud-list")
def cloud_list() -> None:
    """List Genymotion cloud instances."""
    from .cloud import CloudError, Gmsaas

    try:
        settings = load_settings(require=("GENYMOTION_API_TOKEN",))
        instances = Gmsaas(settings.genymotion_api_token).list_instances()
    except (ConfigError, CloudError) as e:
        _fail(str(e))
        return
    if not instances:
        typer.echo("No running instances.")
    for i in instances:
        recipe = (i.get("recipe") or {}).get("name", "")
        typer.echo(f"{i.get('uuid')}  {i.get('state', ''):<10} {i.get('name', ''):<28} {recipe}  adb={i.get('adb_serial') or '-'}")


@app.command("cloud-stop-all")
def cloud_stop_all() -> None:
    """Emergency stop: stop every running Genymotion instance on the account."""
    from .cloud import CloudError, stop_all

    try:
        stopped = stop_all(load_settings(require=("GENYMOTION_API_TOKEN",)))
    except (ConfigError, CloudError) as e:
        _fail(str(e))
        return
    typer.echo("Stopped:\n  " + "\n  ".join(stopped) if stopped else "Nothing was running.")


if __name__ == "__main__":
    app()
