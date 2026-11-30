from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

import uvicorn

from adhd_hub.config import load_settings

log = logging.getLogger("adhd_hub.cli")


def _configure_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def cmd_serve(args: argparse.Namespace) -> int:
    settings = load_settings(Path(args.config) if args.config else None)
    if args.host:
        settings.host = args.host
    if args.port:
        settings.port = args.port
    _configure_logging(args.verbose)
    # Import app factory after settings path known
    from adhd_hub.app import create_app

    app = create_app(settings)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info")
    return 0


def cmd_mcp_stdio(args: argparse.Namespace) -> int:
    """Run the Hub MCP tool catalog over stdio for local MCP clients."""
    settings = load_settings(Path(args.config) if args.config else None)
    _configure_logging(args.verbose)

    from adhd_hub.mcp_app import build_mcp
    from adhd_hub.service import HubService

    mcp = build_mcp(HubService(settings))
    mcp.run(transport="stdio")
    return 0


def cmd_index(args: argparse.Namespace) -> int:
    settings = load_settings(Path(args.config) if args.config else None)
    _configure_logging(args.verbose)
    from adhd_hub.indexer.runner import run_indexer

    result = run_indexer(settings, dry_run=args.dry_run, force=args.force)
    print(result)
    return 0


def cmd_rebuild_wiki(args: argparse.Namespace) -> int:
    settings = load_settings(Path(args.config) if args.config else None)
    from adhd_hub.service import HubService

    svc = HubService(settings)
    path = svc.rebuild_wiki_index()
    print(path)
    return 0


def _backup_passphrase(args: argparse.Namespace) -> str | None:
    if not getattr(args, "prompt_passphrase", False):
        return args.passphrase or None
    from getpass import getpass

    if not sys.stdin.isatty():
        raise SystemExit("--prompt-passphrase requires an interactive terminal")
    value = getpass("Backup passphrase: ")
    if not value:
        raise SystemExit("Backup passphrase is required")
    return value


def cmd_export(args: argparse.Namespace) -> int:
    settings = load_settings(Path(args.config) if args.config else None)
    from contextlib import nullcontext

    from adhd_hub.backup import backlog_storage_guard, export_data_dir, is_encrypted_backup

    passphrase = _backup_passphrase(args)
    out = Path(args.output)
    from adhd_hub.backlog.backup_evidence import policy_needs_export, record_encrypted_export
    from adhd_hub.backlog.journal import stamp

    track = settings.db_path.is_file() and (
        bool(settings.backlog_require_backup_projects) or policy_needs_export(settings.db_path)
    )
    consistent = settings.backlog_enabled or track
    with backlog_storage_guard(settings.data_dir) if consistent else nullcontext():
        cutoff = stamp() if track and passphrase else None
        data = export_data_dir(settings.data_dir, passphrase=passphrase, consistent_database=consistent)
        if passphrase and out.suffix == ".zip":
            out = out.with_suffix(".zip.enc")
        encrypted = is_encrypted_backup(data)
        if cutoff and encrypted:
            fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
                record_encrypted_export(
                    settings.db_path, out, cutoff, os.fstat(stream.fileno())
                )
        else:
            out.write_bytes(data)
    kind = "encrypted" if encrypted else "zip"
    print(f"{out.resolve()} ({kind})")
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    settings = load_settings(Path(args.config) if args.config else None)
    from adhd_hub.backup import backlog_storage_guard, import_data_dir

    passphrase = _backup_passphrase(args)
    archive = Path(args.archive).read_bytes()
    with backlog_storage_guard(settings.data_dir, restore=True):
        result = import_data_dir(
            settings.data_dir,
            archive,
            replace=not args.merge,
            passphrase=passphrase,
        )
        if "hub.sqlite3" in result["restored"]:
            from adhd_hub.backlog.journal import Journal
            from adhd_hub.store import Store

            Journal(Store(settings.db_path)).interrupt_expired(restored=True)
    print(result)
    return 0


def cmd_forge_wiki_paths(args: argparse.Namespace) -> int:
    settings = load_settings(Path(args.config) if args.config else None)
    from adhd_hub.forge.migrate_wiki_paths import apply_forge_wiki_path_cleanup

    result = apply_forge_wiki_path_cleanup(settings, dry_run=not args.apply)
    print(result)
    if result["count"] == 0:
        print("No legacy adhd-hub/wiki paths found in Hub config.")
    elif result.get("applied"):
        print("Updated Hub config. Move remote forge files separately if needed.")
    else:
        print("Dry-run only. Pass --apply to write changes.")
    return 0


def cmd_setup(args: argparse.Namespace) -> int:
    from adhd_hub.connect import expected_cursor_rule_text
    from adhd_hub.project_setup import (
        check_project_guidance,
        install_agent_guidance,
        install_skills,
        print_guidance_check,
        uninstall_agent_guidance,
    )
    from adhd_hub.project_sync import SyncMode, format_sync_report, sync_project

    project = Path(args.path)
    if args.uninstall:
        path, action = uninstall_agent_guidance(project)
        print(f"ADHD Hub project guidance {action}: {path}")
        return 0

    if args.check:
        items = check_project_guidance(
            project,
            expected_cursor_rule=expected_cursor_rule_text(),
            check_skills=True,
        )
        code = print_guidance_check(items)
        from adhd_hub.project_sync import project_has_scoped_hub_skills

        should_check_sync = getattr(args, "project_skills", False) or project_has_scoped_hub_skills(
            project
        )
        if should_check_sync:
            try:
                sync_result = sync_project(project, mode=SyncMode.check)
            except (OSError, ValueError, FileNotFoundError, TypeError) as exc:
                print(f"project sync: {exc}", file=sys.stderr)
                return 1
            print(format_sync_report(sync_result), end="")
            if sync_result.errors or sync_result.needs_sync:
                return 1
        return code

    allow_downgrade = bool(getattr(args, "allow_downgrade", False))
    try:
        path, action = install_agent_guidance(
            project, allow_downgrade=allow_downgrade
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"ADHD Hub project guidance {action}: {path}")

    if getattr(args, "project_skills", False) or getattr(args, "continuity_guard", False):
        sync_source = None
        if Path(args.skills_source).exists():
            sync_source = args.skills_source
        try:
            sync_result = sync_project(
                project,
                source=sync_source,
                mode=SyncMode.apply,
                continuity_guard=bool(getattr(args, "continuity_guard", False)),
                allow_downgrade=allow_downgrade,
            )
        except (OSError, ValueError, FileNotFoundError, TypeError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(format_sync_report(sync_result), end="")
        if not sync_result.ok:
            return 1
        if getattr(args, "continuity_guard", False):
            # Seed optional project config when enabling guard
            toml_path = project / "adhd-hub.toml"
            if not toml_path.is_file():
                toml_path.write_text(
                    "[continuity_guard]\nenabled = true\nmode = \"balanced\"\n"
                    "max_stop_retries = 2\ncheckpoint_after_mutations = 5\n",
                    encoding="utf-8",
                    newline="\n",
                )
                print(f"Wrote {toml_path.name} with continuity_guard.enabled=true")

    if args.install_skills:
        code = install_skills(args.skills_source)
        if code:
            print(
                "AGENTS.md was configured, but the global skills install failed.",
                file=sys.stderr,
            )
            return code
    elif not getattr(args, "project_skills", False) and not getattr(
        args, "continuity_guard", False
    ):
        print(
            "Skills unchanged. Add --project-skills for repo-scoped .agents/skills, "
            "--continuity-guard for Cursor lifecycle hooks, "
            "or --install-skills for global npx installs."
        )
    return 0


def cmd_sync_project(args: argparse.Namespace) -> int:
    from adhd_hub.project_sync import SyncMode, format_sync_report, sync_project

    if args.check and args.dry_run:
        print("Use only one of --check or --dry-run.", file=sys.stderr)
        return 2
    if args.check:
        mode = SyncMode.check
    elif args.dry_run:
        mode = SyncMode.dry_run
    else:
        mode = SyncMode.apply

    agents = [part.strip() for part in (args.agents or "").split(",") if part.strip()]
    source = args.source
    try:
        result = sync_project(
            Path(args.path),
            source=source,
            mode=mode,
            agents=agents or None,
            continuity_guard=bool(getattr(args, "continuity_guard", False)),
            allow_downgrade=bool(getattr(args, "allow_downgrade", False)),
        )
    except (OSError, ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print(format_sync_report(result), end="")
    if result.errors:
        return 1
    if mode == SyncMode.check and result.needs_sync:
        return 1
    return 0


def cmd_connect(args: argparse.Namespace) -> int:
    from adhd_hub.agents import select_agents
    from adhd_hub.connect import print_report, resolve_hub_url, run_connect
    from adhd_hub.connect_login import resolve_cli_token, run_login

    try:
        agents = select_agents(args.agents, non_interactive=args.non_interactive)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    find_roots = [Path(p) for p in (args.find_roots or [])]
    hub_url = resolve_hub_url(args.hub)
    token = resolve_cli_token(args.token, hub_url)
    if (not args.dry_run and not args.no_login and not args.non_interactive
            and sys.stdin.isatty() and not token):
        try:
            token = run_login(hub_url, open_browser=not args.no_browser)
        except (RuntimeError, ConnectionError, ValueError) as exc:
            print(f"CLI login skipped: {exc}", file=sys.stderr)
            token = None
    if args.skills and getattr(args, "project_skills", False):
        print(
            "error: use either --skills (global) or --project-skills (repo), not both",
            file=sys.stderr,
        )
        return 2
    report = run_connect(
        project=Path(args.path),
        hub_url=hub_url,
        agents=agents,
        scope=args.scope,
        install_skills_flag=args.skills,
        skills_source=args.skills_source,
        cursor_rule=args.cursor_rule,
        openclaw_skills=args.openclaw_skills,
        register=args.register,
        find_roots=find_roots or None,
        token=token,
        dry_run=args.dry_run,
        project_skills_flag=bool(getattr(args, "project_skills", False)),
        with_i_have_adhd=args.with_i_have_adhd,
        with_graphify=args.with_graphify,
        with_rtk=args.with_rtk,
        with_superpowers=args.with_superpowers,
        with_context7=args.with_context7,
        with_agent_browser=args.with_agent_browser,
        with_serena=args.with_serena,
        with_ponytail=args.with_ponytail,
        with_humanizer=args.with_humanizer,
    )
    print_report(report, verbose=args.verbose)
    return 0 if report.ok else 1


def cmd_doctor(args: argparse.Namespace) -> int:
    from adhd_hub.connect import print_report, resolve_hub_url, run_doctor
    from adhd_hub.connect_login import resolve_cli_token

    project_arg = args.project or args.path
    project = Path(project_arg) if project_arg else None
    hub_url = resolve_hub_url(args.hub)
    agents = [part.strip() for part in (args.agents or "").split(",") if part.strip()]
    report = run_doctor(
        hub_url=hub_url,
        project=project,
        token=resolve_cli_token(args.token, hub_url),
        agents=agents or None,
    )
    print_report(report, verbose=args.verbose, json_output=args.json)
    continuity_drift = any(
        s.status in {"warn", "error"}
        for s in report.steps
        if s.name.startswith("AGENTS.md")
        or s.name == "Cursor rule"
        or s.name.endswith(" skill")
        or s.name == "project sync"
    )
    return 0 if report.ok and not continuity_drift else 1


def cmd_agents(args: argparse.Namespace) -> int:
    from adhd_hub.agents import AGENTS, diagnose_agents, select_agents, setup_agents
    from adhd_hub.connect import ConnectReport, print_report, resolve_hub_url

    try:
        hub_url = resolve_hub_url(args.hub)
        if args.agent_command in {"setup", "repair"}:
            agents = select_agents(args.agents, non_interactive=args.non_interactive or args.json)
        else:
            agents = select_agents(args.agents, non_interactive=True) if args.agents else list(AGENTS)
        project = Path(args.project) if args.project else None
        if args.agent_command in {"setup", "repair"}:
            dry_run = args.dry_run or (args.agent_command == "repair" and not args.apply)
            report = setup_agents(hub_url=hub_url, agents=agents, project=project,
                                  scope=args.scope or "user", dry_run=dry_run)
            if not dry_run and report.ok:
                diagnostic = diagnose_agents(hub_url=hub_url, agents=agents, project=project,
                                             scope=args.scope or "user")
                report.agent_status = diagnostic.agent_status
                report.steps.extend(diagnostic.steps)
        else:
            report = diagnose_agents(hub_url=hub_url, agents=agents, project=project, scope=args.scope)
        print_report(report, verbose=True, json_output=args.json)
        return 0 if report.ok else 1
    except (ValueError, OSError) as exc:
        report = ConnectReport(hub_url="(unresolved)")
        # Do not echo input URLs, credentials or parser fragments.
        detail = str(exc) if isinstance(exc, ValueError) and str(exc).startswith("No agents") else (
            "Cannot resolve agent setup; check --hub, --project, HOME and permissions"
        )
        report.add("agents", "error", detail)
        print_report(report, verbose=True, json_output=args.json)
        return 2


def cmd_login(args: argparse.Namespace) -> int:
    from adhd_hub.connect import ConnectReport, print_report, resolve_hub_url
    from adhd_hub.connect_login import run_login

    hub_url = resolve_hub_url(args.hub)
    report = ConnectReport(hub_url=hub_url)
    try:
        run_login(hub_url, open_browser=not args.no_browser, report=report)
    except (RuntimeError, ConnectionError, ValueError) as exc:
        report.add("login", "error", str(exc))
        print_report(report, verbose=args.verbose)
        return 1
    print_report(report, verbose=args.verbose)
    return 0


def cmd_logout(args: argparse.Namespace) -> int:
    from adhd_hub.connect import resolve_hub_url
    from adhd_hub.connect_login import resolve_cli_token, run_logout

    hub_url = resolve_hub_url(args.hub)
    run_logout(hub_url, resolve_cli_token(args.token, hub_url))
    print(f"Signed the CLI out of {hub_url} (local session file cleared).")
    return 0


def cmd_use_hub(args: argparse.Namespace) -> int:
    from adhd_hub.connect import print_report, resolve_hub_url, run_use_hub
    from adhd_hub.connect_login import resolve_cli_token, run_login

    hub_url = resolve_hub_url(args.hub)
    agents = [part.strip() for part in (args.agents or "").split(",") if part.strip()]
    token = resolve_cli_token(args.token, hub_url)
    if not args.dry_run and not args.no_login and sys.stdin.isatty() and not token:
        try:
            token = run_login(hub_url, open_browser=not args.no_browser)
        except (RuntimeError, ConnectionError, ValueError) as exc:
            print(f"CLI login skipped: {exc}", file=sys.stderr)
            token = None
    report = run_use_hub(
        hub_url=hub_url,
        project=Path(args.project) if args.project else None,
        agents=agents or None,
        scope=args.scope,
        token=token,
        dry_run=args.dry_run,
    )
    print_report(report, verbose=args.verbose)
    return 0 if report.ok else 1


def build_parser() -> argparse.ArgumentParser:
    from adhd_hub.backlog.cli import register_backlog_cli

    p = argparse.ArgumentParser(prog="adhd-hub", description="ADHD Progress Hub")
    p.add_argument("-c", "--config", help="Path to config.toml")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="Run REST + MCP server")
    serve.add_argument("--host", default=None)
    serve.add_argument("--port", type=int, default=None)
    serve.set_defaults(func=cmd_serve)

    mcp_stdio = sub.add_parser(
        "mcp-stdio",
        help="Run MCP over stdio for local clients and MCP proxies",
    )
    mcp_stdio.set_defaults(func=cmd_mcp_stdio)

    index = sub.add_parser("index", help="Scan local transcripts and POST summaries to hub")
    index.add_argument("--dry-run", action="store_true")
    index.add_argument("--force", action="store_true")
    index.set_defaults(func=cmd_index)

    wiki = sub.add_parser("rebuild-wiki", help="Rebuild wiki INDEX.md from open threads")
    wiki.set_defaults(func=cmd_rebuild_wiki)

    export_p = sub.add_parser("export", help="Export data/ as a migrate zip")
    export_p.add_argument(
        "-o",
        "--output",
        default="adhd-hub-backup.zip",
        help="Output zip path",
    )
    export_secret = export_p.add_mutually_exclusive_group()
    export_secret.add_argument(
        "--passphrase",
        default=None,
        help="Optional passphrase to encrypt the backup (scrypt + Fernet; v1 files still import)",
    )
    export_secret.add_argument(
        "--prompt-passphrase", action="store_true", help="Prompt privately for the encryption passphrase"
    )
    export_p.set_defaults(func=cmd_export)

    import_p = sub.add_parser("import", help="Import a migrate zip into data/")
    import_p.add_argument("archive", help="Path to adhd-hub-backup.zip[.enc]")
    import_p.add_argument(
        "--merge",
        action="store_true",
        help="Do not delete existing files before copy (default replaces)",
    )
    import_secret = import_p.add_mutually_exclusive_group()
    import_secret.add_argument(
        "--passphrase",
        default=None,
        help="Passphrase for an encrypted backup",
    )
    import_secret.add_argument(
        "--prompt-passphrase", action="store_true", help="Prompt privately for the decryption passphrase"
    )
    import_p.set_defaults(func=cmd_import)

    forge_paths = sub.add_parser(
        "forge-wiki-paths",
        help="Migrate legacy forge wiki_path adhd-hub/wiki → repo-root projects/",
    )
    forge_paths.add_argument(
        "--apply",
        action="store_true",
        help="Write config changes (default is dry-run)",
    )
    forge_paths.set_defaults(func=cmd_forge_wiki_paths)

    setup = sub.add_parser(
        "setup",
        help="Add reversible ADHD Hub continuity guidance to a project's AGENTS.md",
    )
    setup.add_argument("path", nargs="?", default=".", help="Project folder (default: .)")
    setup.add_argument(
        "--install-skills",
        action="store_true",
        help="Also run npx skills add <source> -g (global skill install)",
    )
    setup.add_argument(
        "--project-skills",
        action="store_true",
        help=(
            "Install/refresh Hub-owned project-scoped skills under "
            ".agents/skills (deterministic; same as sync-project)"
        ),
    )
    setup.add_argument(
        "--continuity-guard",
        action="store_true",
        help=(
            "Opt-in: install Hub continuity-guard Cursor hooks "
            "(merged into .cursor/hooks.json; does not replace unrelated hooks)"
        ),
    )
    setup.add_argument(
        "--skills-source",
        default="uniskela/adhd-hub",
        help="skills.sh source or local skills path (default: uniskela/adhd-hub)",
    )
    setup.add_argument(
        "--uninstall",
        action="store_true",
        help="Remove only the managed ADHD Hub block from AGENTS.md",
    )
    setup.add_argument(
        "--check",
        action="store_true",
        help="Report Hub guidance/skill drift without writing files",
    )
    setup.add_argument(
        "--refresh",
        action="store_true",
        help="Refresh Hub-managed AGENTS.md block (default behaviour of setup)",
    )
    setup.add_argument(
        "--allow-downgrade",
        action="store_true",
        help=(
            "Overwrite project Hub markers that are newer than this package "
            "(default: refuse)"
        ),
    )
    setup.set_defaults(func=cmd_setup)

    sync_project = sub.add_parser(
        "sync-project",
        help=(
            "Deterministically sync Hub-owned AGENTS block, Cursor rule, "
            "and .agents/skills into a project (no LLM)"
        ),
    )
    sync_project.add_argument(
        "path", nargs="?", default=".", help="Project folder (default: .)"
    )
    sync_project.add_argument(
        "--source",
        default=None,
        help="ADHD Hub checkout or skills parent (default: this package's source tree)",
    )
    sync_project.add_argument(
        "--agents",
        default="cursor,codex",
        help="Comma list controlling optional Cursor rule write (default: cursor,codex)",
    )
    sync_project.add_argument(
        "--check",
        action="store_true",
        help="Report drift without writing; exit 1 when sync is needed",
    )
    sync_project.add_argument(
        "--dry-run",
        action="store_true",
        help="Explain what would change without writing",
    )
    sync_project.add_argument(
        "--continuity-guard",
        action="store_true",
        help=(
            "Opt-in: install/repair Hub continuity-guard Cursor hook integration"
        ),
    )
    sync_project.add_argument(
        "--allow-downgrade",
        action="store_true",
        help=(
            "Overwrite project Hub markers that are newer than this package "
            "(default: refuse)"
        ),
    )
    sync_project.set_defaults(func=cmd_sync_project)

    from adhd_hub.continuity_guard.cli import add_guard_parser

    add_guard_parser(sub)

    connect = sub.add_parser(
        "connect",
        help="Wire MCP, AGENTS.md, optional skills/OpenClaw to a running Hub",
    )
    connect.add_argument("path", nargs="?", default=".", help="Project folder (default: .)")
    connect.add_argument(
        "--hub",
        default=None,
        help="Hub base URL (default: ADHD_HUB_PUBLIC_URL, saved default_hub, or http://127.0.0.1:8787)",
    )
    connect.add_argument(
        "--agents",
        default=os.environ.get("ADHD_HUB_CONNECT_AGENTS", ""),
        help=(
            "Comma list of coding agents for MCP wire-up and skills install "
            "(cursor,codex,claude). Use * for skills on every agent. "
            "Empty prompts with detected agents on a TTY; otherwise explicit targets are required. "
            "Claude maps to skills.sh id claude-code."
        ),
    )
    connect.add_argument(
        "--scope",
        choices=("project", "user"),
        default="project",
        help="Where to write agent MCP config (default: project)",
    )
    connect.add_argument(
        "--skills",
        action="store_true",
        help="Install Hub skills globally via npx skills add -g",
    )
    connect.add_argument(
        "--project-skills",
        action="store_true",
        help="Install Hub-owned skills into this project's .agents/skills (not global)",
    )
    connect.add_argument(
        "--skills-source",
        default="uniskela/adhd-hub",
        help=(
            "For --skills: skills.sh source (default: uniskela/adhd-hub). "
            "For --project-skills: local Hub checkout or skills tree path "
            "(remote owner/repo is not supported; omit to use packaged skills)"
        ),
    )
    connect.add_argument(
        "--cursor-rule",
        action="store_true",
        help="Install .cursor/rules/adhd-hub.mdc in the project",
    )
    connect.add_argument(
        "--openclaw-skills",
        action="store_true",
        help="Also install skills into OpenClaw (-a openclaw)",
    )
    connect.add_argument(
        "--register",
        action="store_true",
        help="Resolve/create the project on the Hub (needs adhd-hub login or ADHD_HUB_AUTH_TOKEN)",
    )
    connect.add_argument(
        "--find-roots",
        nargs="*",
        metavar="DIR",
        help="Scan directories for candidate projects and list them",
    )
    connect.add_argument(
        "--token",
        default=None,
        help="Hub bearer token (default: saved CLI session, then ADHD_HUB_AUTH_TOKEN)",
    )
    connect.add_argument(
        "--no-login",
        action="store_true",
        help="Do not open the browser connect handshake when no session is saved",
    )
    connect.add_argument(
        "--no-browser",
        action="store_true",
        help="Print the connect code instead of opening a browser",
    )
    connect.add_argument(
        "--dry-run",
        action="store_true",
        help="Show planned writes without changing files or calling register",
    )
    connect.add_argument(
        "--with-i-have-adhd",
        action="store_true",
        help="Opt-in: install ayghri/i-have-adhd skill for selected --agents",
    )
    connect.add_argument(
        "--with-graphify",
        action="store_true",
        help="Opt-in: install/register Graphify for selected --agents",
    )
    connect.add_argument(
        "--with-rtk",
        action="store_true",
        help=(
            "Opt-in: install RTK binary when missing (brew, else upstream install.sh) "
            "and run rtk init for selected --agents"
        )
    )
    connect.add_argument(
        "--with-superpowers",
        action="store_true",
        help="Opt-in: best-effort Superpowers setup for selected --agents (mostly manual hints)",
    )
    connect.add_argument(
        "--with-context7",
        action="store_true",
        help="Opt-in: merge Context7 MCP into selected agent configs",
    )
    connect.add_argument(
        "--with-agent-browser",
        action="store_true",
        help="Opt-in: install agent-browser + skill for selected --agents",
    )
    connect.add_argument(
        "--with-serena",
        action="store_true",
        help="Opt-in: install Serena and merge MCP for selected --agents",
    )
    connect.add_argument(
        "--with-ponytail",
        action="store_true",
        help=(
            "Opt-in: install Ponytail for selected --agents "
            "(upstream plugins / Cursor hooks / Gemini extension)"
        ),
    )
    connect.add_argument(
        "--with-humanizer",
        action="store_true",
        help=(
            "Opt-in: install blader/humanizer skill for selected --agents "
            "(on-demand prose rewrite; not auto-applied)"
        ),
    )
    connect.set_defaults(func=cmd_connect)
    connect.add_argument("--non-interactive", action="store_true", help="Never prompt or start CLI login")

    agents_parser = sub.add_parser("agents", help="Set up and diagnose coding agent MCP access")
    agent_commands = agents_parser.add_subparsers(dest="agent_command", required=True)
    for command in ("setup", "status", "doctor", "repair"):
        agent_parser = agent_commands.add_parser(command)
        agent_parser.add_argument("--hub", default=None, help="Hub base URL or /mcp endpoint")
        agent_parser.add_argument("--agents", default=os.environ.get("ADHD_HUB_CONNECT_AGENTS", ""))
        agent_parser.add_argument("--scope", choices=("user", "project"), default=None)
        agent_parser.add_argument("--project", default=None, help="Optional workspace; required for project scope")
        agent_parser.add_argument("--json", action="store_true", help="Emit one JSON diagnostic object")
        agent_parser.add_argument("--non-interactive", action="store_true")
        if command in {"setup", "repair"}:
            agent_parser.add_argument("--dry-run", action="store_true")
        if command == "repair":
            agent_parser.add_argument("--apply", action="store_true", help="Apply the previewed safe repairs")
        agent_parser.set_defaults(func=cmd_agents)

    doctor = sub.add_parser(
        "doctor",
        help="Report Hub reachability and local MCP / AGENTS / skills status",
    )
    doctor.add_argument(
        "path",
        nargs="?",
        default=None,
        help="Optional project folder to inspect",
    )
    doctor.add_argument(
        "--project",
        default=None,
        help="Project folder to inspect (alias for positional path)",
    )
    doctor.add_argument("--hub", default=None, help="Hub base URL")
    doctor.add_argument("--json", action="store_true", help="Emit machine-readable diagnostics")
    doctor.add_argument(
        "--agents",
        default="",
        help=(
            "Optional comma list used for companion install recipes "
            "(same ids as connect --agents)."
        ),
    )
    doctor.add_argument(
        "--token",
        default=None,
        help="Optional bearer token (default: saved CLI session, then ADHD_HUB_AUTH_TOKEN)",
    )
    doctor.set_defaults(func=cmd_doctor)

    login = sub.add_parser(
        "login",
        help="Connect this CLI to a Hub without putting the server token in your shell",
    )
    login.add_argument("--hub", default=None, help="Hub base URL")
    login.add_argument(
        "--no-browser",
        action="store_true",
        help="Print the one-time code instead of opening a browser",
    )
    login.set_defaults(func=cmd_login)

    logout = sub.add_parser("logout", help="Forget the saved CLI session for a Hub")
    logout.add_argument("--hub", default=None, help="Hub base URL")
    logout.add_argument("--token", default=None, help="Optional bearer to revoke")
    logout.set_defaults(func=cmd_logout)

    use_hub = sub.add_parser(
        "use-hub",
        help="Switch preferred Hub host and retarget local MCP configs",
    )
    use_hub.add_argument(
        "hub",
        help="Hub base URL (e.g. https://adhd-hub.example.com)",
    )
    use_hub.add_argument(
        "--project",
        default=".",
        help="Project folder whose agent registrations to inspect (default: .)",
    )
    use_hub.add_argument(
        "--agents",
        default="cursor,codex,claude",
        help="Comma list of agents to retarget (default: cursor,codex,claude)",
    )
    use_hub.add_argument(
        "--scope",
        choices=("project", "user", "both"),
        default="both",
        help="Scope to retarget (default: both = reuse each agent's existing scope)",
    )
    use_hub.add_argument(
        "--token",
        default=None,
        help="Hub bearer token (default: saved CLI session, then ADHD_HUB_AUTH_TOKEN)",
    )
    use_hub.add_argument(
        "--no-login",
        action="store_true",
        help="Do not open the browser connect handshake when no session is saved",
    )
    use_hub.add_argument(
        "--no-browser",
        action="store_true",
        help="Print the connect code instead of opening a browser",
    )
    use_hub.add_argument(
        "--dry-run",
        action="store_true",
        help="Show planned writes without changing files",
    )
    use_hub.set_defaults(func=cmd_use_hub)

    register_backlog_cli(sub)
    return p


def main(argv: list[str] | None = None) -> None:
    # Prefer OS trust (Windows cert store) for Hub HTTPS before any urllib calls.
    from adhd_hub.ssl_trust import ensure_os_truststore

    ensure_os_truststore()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        code = args.func(args)
    except KeyboardInterrupt:
        code = 130
    except Exception as exc:
        log.exception("command failed")
        print(f"error: {exc}", file=sys.stderr)
        code = 1
    raise SystemExit(code)


if __name__ == "__main__":
    main()
