from __future__ import annotations

import html
import io
from contextlib import redirect_stderr, redirect_stdout
import json
from pathlib import Path
from queue import Empty, Queue
import threading
import traceback
from typing import Callable
from urllib.parse import parse_qs

from .cli import run_analyze_jmc_run, run_jmc_browser_export

try:
    import tkinter as tk
    from tkinter import filedialog, ttk

    HAS_TKINTER = True
except Exception:
    HAS_TKINTER = False


class _QueueWriter(io.TextIOBase):
    def __init__(self, queue: Queue[str]) -> None:
        self._queue = queue

    def write(self, s: str) -> int:
        if s:
            self._queue.put(s)
        return len(s)

    def flush(self) -> None:
        return None


def _status_file_path(job_id: str) -> str:
    job = job_id.strip() or "job"
    return str((Path(".jmc_dfs_agent/jmc_status") / f"{job}.json").resolve())


def _page_data_file_path(job_id: str) -> str:
    job = job_id.strip() or "job"
    return str((Path(".jmc_dfs_agent/jmc_status") / f"{job}.page-data.json").resolve())


def _static_dashboard_options_file_path() -> str:
    return str((Path("examples") / "dashboard-options.static.json").resolve())


def _load_dashboard_options_file(path_text: str) -> tuple[list[str], list[str]]:
    path = Path(path_text)
    if not path.exists():
        return [], []
    payload = json.loads(path.read_text(encoding="utf-8"))
    dashboard = payload.get("dashboard", {}) if isinstance(payload, dict) else {}
    customers = [str(item).strip() for item in dashboard.get("customers", []) if str(item).strip()]
    job_types = [str(item).strip() for item in dashboard.get("job_types", []) if str(item).strip()]
    return customers, job_types


def _load_static_dashboard_options() -> tuple[list[str], list[str]]:
    return _load_dashboard_options_file(_static_dashboard_options_file_path())


def _run_export(values: dict[str, str], flags: dict[str, bool]) -> int:
    job_id = values.get("job_id", "").strip()
    if not job_id:
        print("Job ID is required.")
        return 2
    if not values.get("jmc_url", "").strip() and not flags.get("use_current_page", False):
        print("JMC URL is required unless 'Use Current Page' is enabled.")
        return 2
    return run_jmc_browser_export(
        job_id=job_id,
        customer_type=values.get("customer_type", "").strip() or None,
        job_type=values.get("job_type", "").strip() or None,
        run_id=values.get("run_id", "").strip() or None,
        job_match_text=values.get("job_match", "").strip() or None,
        jmc_url=values.get("jmc_url", "").strip(),
        monitor_url=None,
        output_file=_status_file_path(job_id),
        session=values.get("session", "").strip() or "jmc",
        session_name=values.get("session_name", "").strip() or None,
        profile=values.get("profile", "").strip() or None,
        auto_connect=flags.get("auto_connect", False),
        tab_index=None,
        headed=flags.get("headed", True),
        wait_seconds=120,
        manual_login=flags.get("manual_login", True),
        use_current_page=flags.get("use_current_page", False),
        screenshot_file=None,
        page_text_file=None,
        monitor_page_text_file=None,
        page_data_file=_page_data_file_path(job_id),
    )


def _run_analyze(values: dict[str, str]) -> int:
    config_path = values.get("config_path", "").strip()
    if not config_path:
        print("Config TOML path is required.")
        return 2
    return run_analyze_jmc_run(
        config_path=config_path,
        jmc_export_file=_status_file_path(values.get("job_id", "")),
        bucket_override=values.get("bucket_override", "").strip() or None,
        namespace_override=values.get("namespace_override", "").strip() or None,
        job_id_override=values.get("job_id", "").strip() or None,
        owner_email_override=values.get("owner_email_override", "").strip() or None,
        report_root_override=None,
        insights_mode_override=values.get("insights_mode", "").strip() or None,
        insights_model_override=values.get("insights_model", "").strip() or None,
        insights_max_chunk_chars_override=None,
        insights_max_chunks_override=None,
    )


if HAS_TKINTER:
    class JmcDfsUi(tk.Tk):
        def __init__(self, default_config_path: str) -> None:
            super().__init__()
            self.title("JMC DFS Agent")
            self.geometry("1140x760")
            self.minsize(900, 600)

            self._output_queue: Queue[str] = Queue()
            self._task_running = False

            self._build_state(default_config_path)
            self._build_layout()
            self.after(100, self._pump_output)

        def _build_state(self, default_config_path: str) -> None:
            static_customers, static_job_types = _load_static_dashboard_options()
            self.config_path = tk.StringVar(value=default_config_path)
            self.jmc_url = tk.StringVar(value="")
            self.job_id = tk.StringVar(value="")
            self.customer_type = tk.StringVar(value="SYSTEM" if "SYSTEM" in static_customers else (static_customers[0] if static_customers else "SYSTEM"))
            self.job_type = tk.StringVar(value="Setup" if "Setup" in static_job_types else (static_job_types[0] if static_job_types else "Setup"))
            self.run_id = tk.StringVar(value="")
            self.job_match = tk.StringVar(value="")
            self.session = tk.StringVar(value="jmc")
            self.session_name = tk.StringVar(value="")
            self.profile = tk.StringVar(value="")
            self.bucket_override = tk.StringVar(value="")
            self.namespace_override = tk.StringVar(value="")
            self.owner_email_override = tk.StringVar(value="")
            self.insights_mode = tk.StringVar(value="off")
            self.insights_model = tk.StringVar(value="")
            self.manual_login = tk.BooleanVar(value=True)
            self.auto_connect = tk.BooleanVar(value=False)
            self.use_current_page = tk.BooleanVar(value=False)
            self.headed = tk.BooleanVar(value=True)

        def _build_layout(self) -> None:
            root = ttk.Frame(self, padding=12)
            root.pack(fill=tk.BOTH, expand=True)
            static_customers, static_job_types = _load_static_dashboard_options()

            form = ttk.Frame(root)
            form.pack(fill=tk.X)

            self._entry_row(form, 0, "Config TOML", self.config_path, browse_file=True, filetypes=[("TOML", "*.toml"), ("All", "*.*")])
            self._entry_row(form, 1, "JMC URL", self.jmc_url)
            self._entry_row(form, 2, "Job ID", self.job_id)
            self.customer_combo = self._combo_row(
                form,
                3,
                "Customer Type",
                self.customer_type,
                static_customers if static_customers else ["SYSTEM"],
            )
            self.job_type_combo = self._combo_row(
                form,
                4,
                "Job Type",
                self.job_type,
                static_job_types if static_job_types else ["Setup"],
            )
            self._entry_row(form, 5, "Run ID", self.run_id)
            self._entry_row(form, 6, "Job Match Text (optional)", self.job_match)
            self._entry_row(form, 7, "Session", self.session)
            self._entry_row(form, 8, "Session Name (optional)", self.session_name)
            self._entry_row(form, 9, "OCI Profile (optional)", self.profile)
            self._entry_row(form, 10, "Bucket Override (optional)", self.bucket_override)
            self._entry_row(form, 11, "Namespace Override (optional)", self.namespace_override)
            self._entry_row(form, 12, "Owner Email Override (optional)", self.owner_email_override)
            self._entry_row(form, 13, "Insights Mode (off/codex/codex-cli)", self.insights_mode)
            self._entry_row(form, 14, "Insights Model (optional)", self.insights_model)

            flags = ttk.Frame(root)
            flags.pack(fill=tk.X, pady=(8, 0))
            ttk.Checkbutton(flags, text="Manual Login", variable=self.manual_login).pack(side=tk.LEFT, padx=(0, 12))
            ttk.Checkbutton(flags, text="Headed Browser", variable=self.headed).pack(side=tk.LEFT, padx=(0, 12))
            ttk.Checkbutton(flags, text="Auto Connect", variable=self.auto_connect).pack(side=tk.LEFT, padx=(0, 12))
            ttk.Checkbutton(flags, text="Use Current Page", variable=self.use_current_page).pack(side=tk.LEFT, padx=(0, 12))

            buttons = ttk.Frame(root)
            buttons.pack(fill=tk.X, pady=(10, 0))

            self.export_button = ttk.Button(buttons, text="1) Export JMC Status", command=self._start_export)
            self.export_button.pack(side=tk.LEFT, padx=(0, 8))
            self.analyze_button = ttk.Button(buttons, text="2) Analyze From JMC Export", command=self._start_analyze)
            self.analyze_button.pack(side=tk.LEFT, padx=(0, 8))
            self.e2e_button = ttk.Button(buttons, text="Run End-to-End", command=self._start_e2e)
            self.e2e_button.pack(side=tk.LEFT)

            status_frame = ttk.Frame(root)
            status_frame.pack(fill=tk.X, pady=(10, 0))
            self.status_var = tk.StringVar(value="Ready")
            ttk.Label(status_frame, textvariable=self.status_var).pack(side=tk.LEFT)

            output_frame = ttk.Frame(root)
            output_frame.pack(fill=tk.BOTH, expand=True, pady=(10, 0))
            self.output = tk.Text(output_frame, wrap=tk.WORD, height=20)
            scroll = ttk.Scrollbar(output_frame, orient=tk.VERTICAL, command=self.output.yview)
            self.output.configure(yscrollcommand=scroll.set)
            self.output.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            scroll.pack(side=tk.RIGHT, fill=tk.Y)

        def _entry_row(
            self,
            parent: ttk.Frame,
            row: int,
            label: str,
            var: tk.StringVar,
            *,
            browse_file: bool = False,
            filetypes: list[tuple[str, str]] | None = None,
        ) -> None:
            ttk.Label(parent, text=label, width=30).grid(row=row, column=0, sticky=tk.W, pady=2)
            entry = ttk.Entry(parent, textvariable=var)
            entry.grid(row=row, column=1, sticky=tk.EW, pady=2)
            if browse_file:
                ttk.Button(
                    parent,
                    text="Browse",
                    command=lambda: self._pick_file(var, filetypes or [("All", "*.*")]),
                ).grid(row=row, column=2, padx=(8, 0))
            parent.columnconfigure(1, weight=1)

        def _combo_row(
            self,
            parent: ttk.Frame,
            row: int,
            label: str,
            var: tk.StringVar,
            options: list[str],
        ) -> ttk.Combobox:
            ttk.Label(parent, text=label, width=30).grid(row=row, column=0, sticky=tk.W, pady=2)
            combo = ttk.Combobox(parent, textvariable=var, values=options)
            combo.grid(row=row, column=1, sticky=tk.EW, pady=2)
            parent.columnconfigure(1, weight=1)
            return combo

        def _pick_file(self, target_var: tk.StringVar, filetypes: list[tuple[str, str]]) -> None:
            selected = filedialog.askopenfilename(filetypes=filetypes)
            if selected:
                target_var.set(selected)

        def _append_output(self, text: str) -> None:
            self.output.insert(tk.END, text)
            self.output.see(tk.END)

        def _set_busy(self, busy: bool, message: str) -> None:
            self._task_running = busy
            state = tk.DISABLED if busy else tk.NORMAL
            self.export_button.configure(state=state)
            self.analyze_button.configure(state=state)
            self.e2e_button.configure(state=state)
            self.status_var.set(message)

        def _pump_output(self) -> None:
            try:
                while True:
                    chunk = self._output_queue.get_nowait()
                    if chunk == "__TASK_DONE__":
                        self._set_busy(False, "Ready")
                        continue
                    self._append_output(chunk)
            except Empty:
                pass
            self.after(100, self._pump_output)

        def _start_task(self, task_name: str, fn: Callable[[], int]) -> None:
            if self._task_running:
                self._append_output("\nA task is already running.\n")
                return
            self._set_busy(True, f"Running: {task_name}")
            self._append_output(f"\n=== {task_name} ===\n")

            def runner() -> None:
                writer = _QueueWriter(self._output_queue)
                try:
                    with redirect_stdout(writer), redirect_stderr(writer):
                        rc = fn()
                        print(f"\nExit code: {rc}")
                except Exception:
                    self._output_queue.put(traceback.format_exc())
                finally:
                    self._output_queue.put("__TASK_DONE__")

            threading.Thread(target=runner, daemon=True).start()

        def _start_export(self) -> None:
            values = {
                "config_path": self.config_path.get().strip(),
                "jmc_url": self.jmc_url.get().strip(),
                "job_id": self.job_id.get().strip(),
                "customer_type": self.customer_type.get().strip(),
                "job_type": self.job_type.get().strip(),
                "run_id": self.run_id.get().strip(),
                "job_match": self.job_match.get().strip(),
                "session": self.session.get().strip(),
                "session_name": self.session_name.get().strip(),
                "profile": self.profile.get().strip(),
                "bucket_override": self.bucket_override.get().strip(),
                "namespace_override": self.namespace_override.get().strip(),
                "owner_email_override": self.owner_email_override.get().strip(),
                "insights_mode": self.insights_mode.get().strip(),
                "insights_model": self.insights_model.get().strip(),
            }
            flags = {
                "manual_login": self.manual_login.get(),
                "headed": self.headed.get(),
                "auto_connect": self.auto_connect.get(),
                "use_current_page": self.use_current_page.get(),
            }
            self._start_task("JMC Browser Export", lambda: _run_export(values, flags))

        def _start_analyze(self) -> None:
            values = {
                "config_path": self.config_path.get().strip(),
                "job_id": self.job_id.get().strip(),
                "bucket_override": self.bucket_override.get().strip(),
                "namespace_override": self.namespace_override.get().strip(),
                "owner_email_override": self.owner_email_override.get().strip(),
                "insights_mode": self.insights_mode.get().strip(),
                "insights_model": self.insights_model.get().strip(),
            }
            self._start_task("Analyze JMC Run", lambda: _run_analyze(values))

        def _start_e2e(self) -> None:
            values = {
                "config_path": self.config_path.get().strip(),
                "jmc_url": self.jmc_url.get().strip(),
                "job_id": self.job_id.get().strip(),
                "customer_type": self.customer_type.get().strip(),
                "job_type": self.job_type.get().strip(),
                "run_id": self.run_id.get().strip(),
                "job_match": self.job_match.get().strip(),
                "session": self.session.get().strip(),
                "session_name": self.session_name.get().strip(),
                "profile": self.profile.get().strip(),
                "bucket_override": self.bucket_override.get().strip(),
                "namespace_override": self.namespace_override.get().strip(),
                "owner_email_override": self.owner_email_override.get().strip(),
                "insights_mode": self.insights_mode.get().strip(),
                "insights_model": self.insights_model.get().strip(),
            }
            flags = {
                "manual_login": self.manual_login.get(),
                "headed": self.headed.get(),
                "auto_connect": self.auto_connect.get(),
                "use_current_page": self.use_current_page.get(),
            }

            def e2e() -> int:
                export_rc = _run_export(values, flags)
                if export_rc != 0:
                    print(f"Stopping because export failed (rc={export_rc}).")
                    return export_rc
                return _run_analyze(values)

            self._start_task("End-to-End Flow", e2e)


def _run_web_ui(default_config_path: str) -> int:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    static_customers, static_job_types = _load_static_dashboard_options()
    customer_options: list[str] = static_customers if static_customers else ["SYSTEM"]
    job_type_options: list[str] = static_job_types if static_job_types else ["Setup"]

    values: dict[str, str] = {
        "config_path": default_config_path,
        "jmc_url": "",
        "job_id": "",
        "customer_type": "SYSTEM" if "SYSTEM" in customer_options else customer_options[0],
        "job_type": "Setup" if "Setup" in job_type_options else job_type_options[0],
        "run_id": "",
        "job_match": "",
        "session": "jmc",
        "session_name": "",
        "profile": "",
        "bucket_override": "",
        "namespace_override": "",
        "owner_email_override": "",
        "insights_mode": "off",
        "insights_model": "",
    }
    flags: dict[str, bool] = {
        "manual_login": True,
        "headed": True,
        "auto_connect": False,
        "use_current_page": False,
    }
    output_log = ""

    def render_page() -> bytes:
        nonlocal output_log
        checked = lambda key: "checked" if flags.get(key, False) else ""
        esc = lambda key: html.escape(values.get(key, ""))
        def render_select(name: str, selected: str, options: list[str]) -> str:
            normalized = [item for item in options if item.strip()]
            if selected and selected not in normalized:
                normalized = [selected, *normalized]
            if not normalized:
                normalized = [selected] if selected else []
            html_options = []
            for option in normalized:
                selected_attr = " selected" if option == selected else ""
                html_options.append(
                    f'<option value="{html.escape(option)}"{selected_attr}>{html.escape(option)}</option>'
                )
            return f'<select name="{name}" style="width: 934px; padding: 6px;">{"".join(html_options)}</select>'

        body = f"""
<html><head><title>JMC DFS Agent</title><style>
body {{ font-family: Arial, sans-serif; margin: 20px; }}
label {{ display: block; margin-top: 8px; }}
input[type=text] {{ width: 920px; padding: 6px; }}
button {{ margin-top: 10px; margin-right: 8px; padding: 8px 12px; }}
pre {{ background: #111; color: #d9fbd3; padding: 12px; white-space: pre-wrap; }}
</style></head><body>
<h2>JMC DFS Agent (Web UI fallback)</h2>
<form method="post">
<label>Config TOML <input type="text" name="config_path" value="{esc("config_path")}"></label>
<label>JMC URL <input type="text" name="jmc_url" value="{esc("jmc_url")}"></label>
<label>Job ID <input type="text" name="job_id" value="{esc("job_id")}"></label>
<label>Customer Type {render_select("customer_type", values.get("customer_type", ""), customer_options)}</label>
<label>Job Type {render_select("job_type", values.get("job_type", ""), job_type_options)}</label>
<label>Run ID <input type="text" name="run_id" value="{esc("run_id")}"></label>
<label>Job Match Text <input type="text" name="job_match" value="{esc("job_match")}"></label>
<label>Session <input type="text" name="session" value="{esc("session")}"></label>
<label>Session Name <input type="text" name="session_name" value="{esc("session_name")}"></label>
<label>OCI Profile <input type="text" name="profile" value="{esc("profile")}"></label>
<label>Bucket Override <input type="text" name="bucket_override" value="{esc("bucket_override")}"></label>
<label>Namespace Override <input type="text" name="namespace_override" value="{esc("namespace_override")}"></label>
<label>Owner Email Override <input type="text" name="owner_email_override" value="{esc("owner_email_override")}"></label>
<label>Insights Mode (off/codex/codex-cli) <input type="text" name="insights_mode" value="{esc("insights_mode")}"></label>
<label>Insights Model (optional) <input type="text" name="insights_model" value="{esc("insights_model")}"></label>
<label><input type="checkbox" name="manual_login" {checked("manual_login")}> Manual Login</label>
<label><input type="checkbox" name="headed" {checked("headed")}> Headed Browser</label>
<label><input type="checkbox" name="auto_connect" {checked("auto_connect")}> Auto Connect</label>
<label><input type="checkbox" name="use_current_page" {checked("use_current_page")}> Use Current Page</label>
<button type="submit" name="action" value="export">1) Export JMC Status</button>
<button type="submit" name="action" value="analyze">2) Analyze From JMC Export</button>
<button type="submit" name="action" value="e2e">Run End-to-End</button>
</form>
<h3>Output</h3>
<pre>{html.escape(output_log[-15000:])}</pre>
</body></html>
"""
        return body.encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            payload = render_page()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self) -> None:  # noqa: N802
            nonlocal output_log
            nonlocal customer_options
            nonlocal job_type_options
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode("utf-8")
            parsed = parse_qs(body)
            for key in values:
                values[key] = parsed.get(key, [""])[0]
            for key in flags:
                flags[key] = key in parsed
            action = parsed.get("action", [""])[0]

            stream = io.StringIO()
            with redirect_stdout(stream), redirect_stderr(stream):
                if action == "export":
                    rc = _run_export(values, flags)
                    print(f"\nExit code: {rc}")
                elif action == "analyze":
                    rc = _run_analyze(values)
                    print(f"\nExit code: {rc}")
                elif action == "e2e":
                    export_rc = _run_export(values, flags)
                    print(f"\nExport exit code: {export_rc}")
                    if export_rc == 0:
                        analyze_rc = _run_analyze(values)
                        print(f"Analyze exit code: {analyze_rc}")
                else:
                    print("Unknown action.")
            output_log = output_log + "\n\n=== action: " + action + " ===\n" + stream.getvalue()

            payload = render_page()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 8765), Handler)
    print("tkinter is not available, starting Web UI fallback.")
    print("Open http://127.0.0.1:8765 in your browser. Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def launch_ui(default_config_path: str) -> int:
    if HAS_TKINTER:
        app = JmcDfsUi(default_config_path=default_config_path)
        app.mainloop()
        return 0
    return _run_web_ui(default_config_path)
