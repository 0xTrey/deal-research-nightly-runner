#!/usr/bin/env python3
"""Nightly and manual runner for deal research generation."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shlex
import subprocess
import sys
import time
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

PROJECTS_ROOT = Path(
    os.environ.get(
        "FOLLOZE_PROJECTS_ROOT",
        str(Path(__file__).resolve().parent.parent),
    )
).expanduser()
GOOGLE_WORKSPACE_PATH = Path(
    os.environ.get("GOOGLE_WORKSPACE_PATH", str(PROJECTS_ROOT / "google-workspace"))
).expanduser()
if GOOGLE_WORKSPACE_PATH.exists():
    sys.path.insert(0, str(GOOGLE_WORKSPACE_PATH))

WATCH_SCRIPT = Path(
    os.environ.get(
        "WATCH_TOMORROW_MEETINGS_SCRIPT",
        str(PROJECTS_ROOT / "watch-tomorrow-meetings" / "watch_tomorrow_meetings.py"),
    )
).expanduser()
DEAL_RESEARCH_SCRIPT = Path(
    os.environ.get(
        "DEAL_RESEARCH_SCRIPT",
        str(PROJECTS_ROOT / "deal-research" / "deal_research.py"),
    )
).expanduser()
MEETINGS_JSON = Path(
    os.environ.get(
        "WATCH_TOMORROW_MEETINGS_JSON",
        str(Path("~/.local/share/watch-tomorrow-meetings/tomorrow_meetings.json").expanduser()),
    )
).expanduser()
LEDGER_PATH = Path("~/.local/share/deal-research-nightly-runner/seen_companies.json").expanduser()
LOG_DIR = Path("~/.local/share/deal-research-nightly-runner/runs").expanduser()
DEAL_INDEX_PATH = Path(
    os.environ.get("OPENCLAW_DEAL_INDEX_PATH", str(Path("~/.openclaw/deal-index.json").expanduser()))
).expanduser()

INTERNAL_DOMAIN = "folloze.com"
PYTHON = sys.executable
JSON_RESULT_PREFIX = "RUN_RESULT_JSON:"
DISCORD_TARGET = os.environ.get("DEAL_RESEARCH_DISCORD_TARGET", "channel:example")
ALERT_EMAIL = os.environ.get("DEAL_RESEARCH_ALERT_EMAIL", "trey.harnden@folloze.com")
OPENCLAW_CLI = os.environ.get("OPENCLAW_CLI", "openclaw")


def validate_paths() -> bool:
    missing: list[Path] = []
    for path in (WATCH_SCRIPT, DEAL_RESEARCH_SCRIPT):
        if not path.exists():
            missing.append(path)
    if missing:
        print("ERROR: required script paths are missing:")
        for path in missing:
            print(f"  - {path}")
        return False
    return True


class Tee:
    """Write to stdout and a file at the same time."""

    def __init__(self, log_path: Path) -> None:
        self._stdout = sys.stdout
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self._logfile = open(log_path, "w", buffering=1, encoding="utf-8")

    def write(self, msg: str) -> None:
        self._stdout.write(msg)
        self._logfile.write(msg)

    def flush(self) -> None:
        self._stdout.flush()
        self._logfile.flush()

    def close(self) -> None:
        self._logfile.close()
        sys.stdout = self._stdout


class JsonlLogger:
    def __init__(self, path: Path, run_id: str) -> None:
        self.path = path
        self.run_id = run_id
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, **fields: Any) -> None:
        payload = {
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "run_id": self.run_id,
            **fields,
        }
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, sort_keys=True) + "\n")


def _register_in_deal_index(domain: str, company_name: str, doc_url: str) -> None:
    if not doc_url:
        return
    match = re.search(r"/document/d/([^/]+)", doc_url)
    if not match:
        print(f"  WARNING: could not extract doc_id from {doc_url}")
        return
    doc_id = match.group(1)

    if DEAL_INDEX_PATH.exists():
        try:
            index = json.loads(DEAL_INDEX_PATH.read_text())
        except Exception:
            index = {"updated_at": "", "deal_count": 0, "deals": {}}
    else:
        DEAL_INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
        index = {"updated_at": "", "deal_count": 0, "deals": {}}

    deals = index.setdefault("deals", {})
    deals[domain] = {
        "doc_id": doc_id,
        "name": company_name,
        "domain": domain,
        "folder_id": "",
        "folder_path": "My Drive/Deal Research Initial Folder",
        "created_time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "modified_time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "last_accessed": None,
        "status": "active",
    }
    index["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    index["deal_count"] = len(deals)
    DEAL_INDEX_PATH.write_text(json.dumps(index, indent=2) + "\n")
    print(f"  Registered in deal index: {domain} → {doc_id[:20]}...")


def load_ledger() -> dict[str, Any]:
    if not LEDGER_PATH.exists():
        return {}
    try:
        return json.loads(LEDGER_PATH.read_text())
    except Exception:
        return {}


def save_ledger(ledger: dict[str, Any]) -> None:
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    LEDGER_PATH.write_text(json.dumps(ledger, indent=2) + "\n")


def run_watch_script() -> bool:
    print("[1/4] Scanning tomorrow's calendar...")
    result = subprocess.run(
        [PYTHON, str(WATCH_SCRIPT), "--internal-domain", INTERNAL_DOMAIN],
        capture_output=True,
        text=True,
    )
    if result.stdout.strip():
        print(result.stdout.strip())
    if result.returncode != 0:
        print(f"  ERROR: watch_tomorrow_meetings exited {result.returncode}")
        if result.stderr.strip():
            print(result.stderr.strip())
        return False
    return True


def load_meetings() -> list[dict[str, Any]]:
    if not MEETINGS_JSON.exists():
        print(f"  WARNING: {MEETINGS_JSON} not found")
        return []
    try:
        payload = json.loads(MEETINGS_JSON.read_text())
    except Exception as exc:
        print(f"  ERROR reading meetings JSON: {exc}")
        return []
    return payload.get("events", [])


def unique_targets(events: list[dict[str, Any]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    targets: list[dict[str, str]] = []
    for event in events:
        domain = (event.get("account_domain") or "").strip().lower()
        if not domain or domain in seen:
            continue
        seen.add(domain)
        company_name = (
            event.get("account_name_guess")
            or domain.split(".")[0].replace("-", " ").title()
        )
        targets.append(
            {
                "domain": domain,
                "company_name": company_name,
                "champion_name": event.get("champion_name_guess") or "",
                "event_summary": event.get("summary", ""),
            }
        )
    return targets


def _parse_run_result(output: str) -> dict[str, Any] | None:
    for line in reversed(output.splitlines()):
        if not line.startswith(JSON_RESULT_PREFIX):
            continue
        try:
            return json.loads(line.split(JSON_RESULT_PREFIX, 1)[1].strip())
        except json.JSONDecodeError:
            return None
    return None


def _successful_entry(entry: dict[str, Any] | None) -> bool:
    if not entry:
        return False
    return entry.get("status") == "success" and bool(entry.get("doc_url"))


def _build_alert_subject(status: str, company_name: str | None = None) -> str:
    if company_name:
        return f"[deal-research] {status}: {company_name}"
    return f"[deal-research] {status}"


def _build_alert_body(
    *,
    run_id: str,
    company_name: str,
    domain: str,
    status: str,
    failed_sections: list[str],
    degraded_sections: list[str],
    provider_failures: list[dict[str, Any]],
    log_path: Path,
    doc_url: str,
    rerun_command: str,
) -> str:
    lines = [
        f"run id: {run_id}",
        f"company: {company_name}",
        f"domain: {domain}",
        f"status: {status}",
        f"failed sections: {', '.join(failed_sections) if failed_sections else 'none'}",
        f"degraded sections: {', '.join(degraded_sections) if degraded_sections else 'none'}",
        f"log path: {log_path}",
        f"doc url: {doc_url or 'none'}",
        f"rerun command: {rerun_command}",
    ]
    if provider_failures:
        lines.append("")
        lines.append("provider failures:")
        for failure in provider_failures[:8]:
            lines.append(
                f"- {failure.get('provider_type')}:{failure.get('provider_name')} "
                f"[{failure.get('error_class')}] {failure.get('error_message')}"
            )
    return "\n".join(lines)


def _rerun_command(target: dict[str, str]) -> str:
    args = [
        str(Path(__file__).resolve().parent / "bootstrap.sh"),
        "company",
        target["company_name"],
        target["domain"],
        "--force",
    ]
    if target.get("champion_name"):
        args.append(target["champion_name"])
    return shlex.join(args)


def send_alert(subject: str, body: str, *, logger: JsonlLogger, company_name: str | None = None) -> None:
    logger.log(
        section="alerts",
        provider_type="workflow",
        provider_name="alerts",
        status="started",
        company_name=company_name or "",
        subject=subject,
    )

    try:
        subprocess.run(
            [
                OPENCLAW_CLI,
                "message",
                "send",
                "--channel",
                "discord",
                "--target",
                DISCORD_TARGET,
                "--message",
                f"{subject}\n\n{body}",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
        logger.log(
            section="alerts",
            provider_type="discord",
            provider_name="openclaw",
            status="success",
            company_name=company_name or "",
        )
    except Exception as exc:
        logger.log(
            section="alerts",
            provider_type="discord",
            provider_name="openclaw",
            status="failure",
            company_name=company_name or "",
            error_message=str(exc),
        )

    try:
        from google_workspace import gmail

        gmail.send_email(
            to=ALERT_EMAIL,
            subject=subject,
            body_html=f"<pre>{html.escape(body)}</pre>",
            body_text=body,
        )
        logger.log(
            section="alerts",
            provider_type="email",
            provider_name="gmail",
            status="success",
            company_name=company_name or "",
        )
    except Exception as exc:
        logger.log(
            section="alerts",
            provider_type="email",
            provider_name="gmail",
            status="failure",
            company_name=company_name or "",
            error_message=str(exc),
        )


def run_preflight(*, logger: JsonlLogger) -> tuple[bool, dict[str, Any]]:
    print("[0/4] Running preflight...")
    result = subprocess.run(
        [PYTHON, str(DEAL_RESEARCH_SCRIPT), "doctor", "--json"],
        capture_output=True,
        text=True,
        timeout=900,
    )
    payload: dict[str, Any] | None = None
    if result.stdout.strip():
        try:
            payload = json.loads(result.stdout.strip().splitlines()[-1])
        except json.JSONDecodeError:
            payload = None
    if payload is None:
        payload = {
            "ok": False,
            "checks": [],
            "raw_stdout": result.stdout,
            "raw_stderr": result.stderr,
        }

    logger.log(
        section="preflight",
        provider_type="workflow",
        provider_name="doctor",
        status="success" if result.returncode == 0 and payload.get("ok") else "failure",
    )

    if payload.get("ok"):
        print("  Preflight passed.")
        return True, payload

    print("  Preflight failed.")
    for check in payload.get("checks", []):
        print(f"    [{check.get('status')}] {check.get('name')}: {check.get('message')}")
    return False, payload


def run_deal_research(
    target: dict[str, str],
    *,
    parent_run_id: str,
    jsonl_path: Path,
    force_failures: list[str],
    smoke_test: bool,
) -> tuple[dict[str, Any], str]:
    child_run_id = f"{parent_run_id}-{uuid.uuid4().hex[:6]}"
    command = [
        PYTHON,
        str(DEAL_RESEARCH_SCRIPT),
        target["company_name"],
        target["domain"],
    ]
    if target.get("champion_name"):
        command.append(target["champion_name"])
    command.extend(["--json", "--no-browser"])
    if smoke_test:
        command.append("--smoke-test")
    for forced in force_failures:
        command.extend(["--force-failure", forced])

    env = {
        **os.environ,
        "SKIP_BROWSER": "1",
        "DEAL_RESEARCH_RUN_ID": child_run_id,
        "DEAL_RESEARCH_JSONL_PATH": str(jsonl_path),
    }

    print(f"  Running deal_research.py for {target['company_name']} [{target['domain']}]...")
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            env=env,
            timeout=3600,
        )
    except subprocess.TimeoutExpired:
        return {
            "run_id": child_run_id,
            "company_name": target["company_name"],
            "domain": target["domain"],
            "status": "error",
            "doc_created": False,
            "doc_url": "",
            "failed_sections": [],
            "degraded_sections": [],
            "provider_failures": [],
            "blocked_reason": "deal_research.py timed out",
            "jsonl_log_path": str(jsonl_path),
        }, ""

    combined_output = result.stdout + result.stderr
    for line in combined_output.splitlines():
        print(f"    {line}")

    payload = _parse_run_result(combined_output)
    if payload is None:
        payload = {
            "run_id": child_run_id,
            "company_name": target["company_name"],
            "domain": target["domain"],
            "status": "error",
            "doc_created": False,
            "doc_url": "",
            "failed_sections": [],
            "degraded_sections": [],
            "provider_failures": [],
            "blocked_reason": f"result parsing failed (exit={result.returncode})",
            "jsonl_log_path": str(jsonl_path),
        }
    return payload, combined_output


def _update_ledger_entry(
    ledger: dict[str, Any],
    target: dict[str, str],
    run_result: dict[str, Any],
    *,
    human_log_path: Path,
) -> None:
    existing = ledger.get(target["domain"], {})
    ledger[target["domain"]] = {
        "company_name": target["company_name"],
        "champion_name": target.get("champion_name", ""),
        "status": run_result.get("status", "error"),
        "doc_url": run_result.get("doc_url", ""),
        "doc_created": run_result.get("doc_created", False),
        "failed_sections": run_result.get("failed_sections", []),
        "degraded_sections": run_result.get("degraded_sections", []),
        "provider_failures": run_result.get("provider_failures", []),
        "run_id": run_result.get("run_id", ""),
        "jsonl_log_path": run_result.get("jsonl_log_path", ""),
        "human_log_path": str(human_log_path),
        "last_attempt_at": datetime.now().astimezone().isoformat(),
        "last_success_at": (
            datetime.now().astimezone().isoformat()
            if run_result.get("status") == "success"
            else existing.get("last_success_at", "")
        ),
        "researched_at": (
            date.today().isoformat()
            if run_result.get("status") == "success"
            else existing.get("researched_at", "")
        ),
    }


def _write_summary(run_id: str, run_summary: list[dict[str, Any]]) -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    summary_path = LOG_DIR / f"{run_id}-summary.json"
    latest_path = LOG_DIR / "run_summary.json"
    payload = {
        "run_id": run_id,
        "generated_at": datetime.now().astimezone().isoformat(),
        "results": run_summary,
    }
    serialized = json.dumps(payload, indent=2) + "\n"
    summary_path.write_text(serialized)
    latest_path.write_text(serialized)
    return summary_path


def _handle_single_target(
    target: dict[str, str],
    *,
    ledger: dict[str, Any],
    human_log_path: Path,
    logger: JsonlLogger,
    parent_run_id: str,
    jsonl_path: Path,
    force_failures: list[str],
    smoke_test: bool,
) -> dict[str, Any]:
    run_result, _ = run_deal_research(
        target,
        parent_run_id=parent_run_id,
        jsonl_path=jsonl_path,
        force_failures=force_failures,
        smoke_test=smoke_test,
    )
    _update_ledger_entry(ledger, target, run_result, human_log_path=human_log_path)
    save_ledger(ledger)

    if run_result.get("doc_url"):
        _register_in_deal_index(target["domain"], target["company_name"], run_result["doc_url"])

    rerun_command = _rerun_command(target)

    if run_result.get("status") in {"blocked", "error"} or run_result.get("degraded_sections"):
        body = _build_alert_body(
            run_id=run_result.get("run_id", parent_run_id),
            company_name=target["company_name"],
            domain=target["domain"],
            status=run_result.get("status", "error"),
            failed_sections=run_result.get("failed_sections", []),
            degraded_sections=run_result.get("degraded_sections", []),
            provider_failures=run_result.get("provider_failures", []),
            log_path=human_log_path,
            doc_url=run_result.get("doc_url", ""),
            rerun_command=rerun_command,
        )
        send_alert(
            _build_alert_subject(run_result.get("status", "error"), target["company_name"]),
            body,
            logger=logger,
            company_name=target["company_name"],
        )

    return {
        "company": target["company_name"],
        "domain": target["domain"],
        "status": run_result.get("status", "error"),
        "failed_sections": run_result.get("failed_sections", []),
        "degraded_sections": run_result.get("degraded_sections", []),
        "doc_url": run_result.get("doc_url", ""),
        "run_id": run_result.get("run_id", ""),
        "jsonl_log_path": run_result.get("jsonl_log_path", ""),
    }


def run_nightly(args: argparse.Namespace, *, run_id: str, human_log_path: Path, logger: JsonlLogger) -> int:
    if not validate_paths():
        return 1

    preflight_ok, preflight_payload = run_preflight(logger=logger)
    if not preflight_ok:
        send_alert(
            _build_alert_subject("bootstrap failed"),
            json.dumps(preflight_payload, indent=2),
            logger=logger,
        )
        return 1

    if not run_watch_script():
        send_alert(
            _build_alert_subject("watch-tomorrow failed"),
            f"run id: {run_id}\nlog path: {human_log_path}\nwatch script failed before target selection.",
            logger=logger,
        )
        return 1

    events = load_meetings()
    targets = unique_targets(events)
    print(f"\n[2/4] {len(targets)} unique external company/companies for tomorrow")
    for target in targets:
        champion = target["champion_name"] or "(none)"
        print(f"  - {target['company_name']} [{target['domain']}] champion: {champion}")

    if not targets:
        print("\nNothing to research. Done.")
        return 0

    ledger = load_ledger()
    run_summary: list[dict[str, Any]] = []
    executable_targets = [
        target
        for target in targets
        if args.force or not _successful_entry(ledger.get(target["domain"]))
    ]

    print("\n[3/4] Running deal research for queued companies...")
    for index, target in enumerate(targets):
        existing = ledger.get(target["domain"])
        if not args.force and _successful_entry(existing):
            print(
                f"\n  SKIP {target['company_name']} [{target['domain']}] "
                f"— already researched {existing.get('researched_at', '?')}"
            )
            run_summary.append(
                {
                    "company": target["company_name"],
                    "domain": target["domain"],
                    "status": "skipped",
                    "failed_sections": [],
                    "degraded_sections": [],
                    "doc_url": existing.get("doc_url", ""),
                    "run_id": existing.get("run_id", ""),
                    "jsonl_log_path": existing.get("jsonl_log_path", ""),
                }
            )
            continue

        print(f"\n  RESEARCH: {target['company_name']} [{target['domain']}]")
        run_summary.append(
            _handle_single_target(
                target,
                ledger=ledger,
                human_log_path=human_log_path,
                logger=logger,
                parent_run_id=run_id,
                jsonl_path=logger.path,
                force_failures=args.force_failure,
                smoke_test=args.smoke_test,
            )
        )

        if executable_targets and index < len(targets) - 1 and target != executable_targets[-1]:
            print("  Waiting 20s before next company...")
            time.sleep(20)

    summary_path = _write_summary(run_id, run_summary)

    blocked_or_error = [
        item for item in run_summary if item["status"] in {"blocked", "error"}
    ]
    degraded = [item for item in run_summary if item["degraded_sections"]]

    print(f"\n[4/4] Summary written to {summary_path}")
    print(f"  Blocked/Error: {len(blocked_or_error)}")
    print(f"  Degraded: {len(degraded)}")

    if blocked_or_error or degraded:
        send_alert(
            _build_alert_subject("nightly summary"),
            json.dumps(
                {
                    "run_id": run_id,
                    "blocked_or_error": blocked_or_error,
                    "degraded": degraded,
                    "summary_path": str(summary_path),
                    "log_path": str(human_log_path),
                },
                indent=2,
            ),
            logger=logger,
        )

    return 0 if not blocked_or_error else 1


def run_company(args: argparse.Namespace, *, run_id: str, human_log_path: Path, logger: JsonlLogger) -> int:
    if not validate_paths():
        return 1

    preflight_ok, preflight_payload = run_preflight(logger=logger)
    if not preflight_ok:
        send_alert(
            _build_alert_subject("bootstrap failed", args.company_name),
            json.dumps(preflight_payload, indent=2),
            logger=logger,
            company_name=args.company_name,
        )
        return 1

    ledger = load_ledger()
    existing = ledger.get(args.domain.lower())
    if not args.force and _successful_entry(existing):
        print(
            f"SKIP {args.company_name} [{args.domain}] — already marked successful. "
            "Use --force to rerun."
        )
        return 0

    target = {
        "company_name": args.company_name,
        "domain": args.domain.lower(),
        "champion_name": args.champion_name or "",
        "event_summary": "",
    }
    result = _handle_single_target(
        target,
        ledger=ledger,
        human_log_path=human_log_path,
        logger=logger,
        parent_run_id=run_id,
        jsonl_path=logger.path,
        force_failures=args.force_failure,
        smoke_test=args.smoke_test,
    )
    _write_summary(run_id, [result])
    return 0 if result["status"] in {"success", "smoke_test"} else 1


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Nightly and manual runner for deal research.")
    subparsers = parser.add_subparsers(dest="command")

    nightly_parser = subparsers.add_parser("nightly", help="Run the nightly meeting-driven workflow.")
    nightly_parser.add_argument("--force", action="store_true", help="Rerun companies even if the ledger says success.")
    nightly_parser.add_argument(
        "--force-failure",
        action="append",
        default=[],
        help="Pass through provider failure injection to deal_research.py.",
    )
    nightly_parser.add_argument("--smoke-test", action="store_true", help="Run without creating final Google Docs.")

    company_parser = subparsers.add_parser("company", help="Run one company manually.")
    company_parser.add_argument("company_name")
    company_parser.add_argument("domain")
    company_parser.add_argument("champion_name", nargs="?")
    company_parser.add_argument("--force", action="store_true", help="Ignore a successful ledger entry and rerun.")
    company_parser.add_argument(
        "--force-failure",
        action="append",
        default=[],
        help="Pass through provider failure injection to deal_research.py.",
    )
    company_parser.add_argument("--smoke-test", action="store_true", help="Run without creating final Google Docs.")

    doctor_parser = subparsers.add_parser("doctor", help="Run preflight only.")
    doctor_parser.add_argument("--json", action="store_true", help="Emit JSON only.")

    if not argv:
        return parser.parse_args(["nightly"])
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    run_id = f"runner-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    human_log_path = LOG_DIR / f"{run_id}.log"
    jsonl_path = LOG_DIR / f"{run_id}.jsonl"

    tee = Tee(human_log_path)
    sys.stdout = tee
    logger = JsonlLogger(jsonl_path, run_id)

    try:
        print(f"\n{'=' * 60}")
        print("Deal Research Runner")
        print(f"{'=' * 60}")
        print(f"Run ID: {run_id}")
        print(f"Mode: {args.command or 'nightly'}")
        print(f"Started: {datetime.now().astimezone().isoformat()}")
        print(f"Human Log: {human_log_path}")
        print(f"JSONL Log: {jsonl_path}")
        print(f"{'=' * 60}\n")

        if args.command == "doctor":
            ok, payload = run_preflight(logger=logger)
            if args.json:
                print(json.dumps(payload, sort_keys=True))
            return 0 if ok else 1
        if args.command == "company":
            return run_company(args, run_id=run_id, human_log_path=human_log_path, logger=logger)
        return run_nightly(args, run_id=run_id, human_log_path=human_log_path, logger=logger)
    finally:
        tee.close()


if __name__ == "__main__":
    raise SystemExit(main())
