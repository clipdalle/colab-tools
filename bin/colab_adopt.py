#!/usr/bin/env python3
"""
colab-adopt: Adopt browser-opened Google Colab [?] runtimes into google-colab-cli,
or cleanly unassign orphaned [?] web runtimes without burning Compute Units.

Bypasses the google-colab-cli 0.8.0 30-second POST /tun/m/assign 503 gateway bug
by adopting runtimes provisioned via the Colab Web UI into colab-cli's StateStore.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple


def _apply_profile_env(profile_home: Optional[str]) -> None:
    if not profile_home:
        return
    p = Path(profile_home).expanduser().resolve()
    if not p.is_dir():
        print(f"Error: --profile-home directory does not exist: {p}", file=sys.stderr)
        raise SystemExit(2)
    os.environ["HOME"] = str(p)
    os.environ["XDG_CONFIG_HOME"] = str(p / ".config")
    os.environ["XDG_DATA_HOME"] = str(p / ".local" / "share")


def _hardware_label(a) -> str:
    acc = getattr(a.accelerator, "name", str(a.accelerator))
    var = getattr(a.variant, "name", str(a.variant))
    if acc and acc != "NONE":
        return acc
    if var == "DEFAULT":
        return "CPU"
    return var


def _shape_label(a) -> str:
    sh = getattr(a.machine_shape, "name", str(a.machine_shape))
    return "High-RAM" if sh == "HIGH_RAM" else "Standard"


def _is_gpu_or_tpu(a) -> bool:
    var = getattr(a.variant, "name", str(a.variant))
    acc = getattr(a.accelerator, "name", str(a.accelerator))
    return var in ("GPU", "TPU") or (acc not in ("NONE", ""))


def _pick_auto_name(a, existing_names: set) -> str:
    hw = _hardware_label(a).lower()
    base = re.sub(r"[^a-z0-9_-]+", "-", hw).strip("-") or "colab"
    if base not in existing_names:
        return base
    i = 2
    while f"{base}-{i}" in existing_names:
        i += 1
    return f"{base}-{i}"


def _load_state():
    try:
        from colab_cli.common import State  # type: ignore
    except ImportError:
        print(
            "Error: `colab_cli` not found in this Python environment.\n"
            "Install `google-colab-cli` or set COLAB_CLI_PYTHON=/path/to/colab-venv/bin/python.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    state = State()
    local_sessions, assignments = state.sync_sessions()
    ep_to_name: Dict[str, str] = {s.endpoint: name for name, s in local_sessions.items()}
    return state, local_sessions, assignments, ep_to_name


def cmd_list(args: argparse.Namespace) -> int:
    _state, _local, assignments, ep_to_name = _load_state()
    if not assignments:
        print("[colab-adopt] No active sessions found on server.")
        return 0

    rows: List[Tuple[str, str, str, str, str]] = []
    for a in assignments:
        local_name = ep_to_name.get(a.endpoint, "[?] web")
        rows.append(
            (
                local_name,
                a.endpoint,
                _hardware_label(a),
                _shape_label(a),
                getattr(a.variant, "name", str(a.variant)),
            )
        )

    headers = ("LOCAL NAME", "ENDPOINT", "HARDWARE", "SHAPE", "VARIANT")
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*headers))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print(fmt.format(*r))
    return 0


def cmd_adopt(args: argparse.Namespace) -> int:
    from colab_cli.state import SessionState  # type: ignore

    state, local_sessions, assignments, ep_to_name = _load_state()
    if not assignments:
        print("[colab-adopt] No active sessions found on server. Open a runtime in Colab Web UI first.")
        return 1

    targets = []
    if args.endpoint:
        matches = [a for a in assignments if a.endpoint == args.endpoint or a.endpoint.startswith(args.endpoint)]
        if not matches:
            print(f"[colab-adopt] Endpoint not found: {args.endpoint}", file=sys.stderr)
            return 1
        if len(matches) > 1:
            print(
                f"[colab-adopt] Ambiguous prefix '{args.endpoint}', matches: {[m.endpoint for m in matches]}",
                file=sys.stderr,
            )
            return 1
        targets = matches
    elif args.all:
        targets = [a for a in assignments if (a.endpoint not in ep_to_name or args.force)]
        if args.gpu_only:
            targets = [a for a in targets if _is_gpu_or_tpu(a)]
    else:
        unadopted = [a for a in assignments if a.endpoint not in ep_to_name]
        if args.gpu_only:
            unadopted = [a for a in unadopted if _is_gpu_or_tpu(a)]
        else:
            # Prefer GPU/TPU runtimes if both GPU and idle CPU web runtimes exist
            gpu_unadopted = [a for a in unadopted if _is_gpu_or_tpu(a)]
            if gpu_unadopted:
                unadopted = gpu_unadopted

        if not unadopted:
            print("[colab-adopt] No unadopted sessions found. Use `colab-adopt list` to inspect existing sessions.")
            return 1
        if len(unadopted) > 1:
            print("[colab-adopt] Multiple unadopted sessions found; pass an endpoint or `--all`:")
            for a in unadopted:
                print(f"  - {a.endpoint}  ({_hardware_label(a)} / {_shape_label(a)})")
            return 1
        targets = unadopted

    if args.name and len(targets) > 1:
        print("[colab-adopt] Cannot use --name when adopting multiple sessions.", file=sys.stderr)
        return 2

    existing_names = set(local_sessions.keys())
    adopted_count = 0
    for a in targets:
        if a.endpoint in ep_to_name and not args.force:
            print(f"[colab-adopt] Already adopted: {a.endpoint} as '{ep_to_name[a.endpoint]}' (use --force to rebind)")
            continue

        name = args.name if args.name else _pick_auto_name(a, existing_names)
        if name in existing_names and not args.force:
            print(f"[colab-adopt] Session name '{name}' already exists (use --force to overwrite).", file=sys.stderr)
            return 1

        if a.endpoint in ep_to_name and ep_to_name[a.endpoint] != name:
            state.prune_session(ep_to_name[a.endpoint])
            existing_names.discard(ep_to_name[a.endpoint])

        info = a.runtime_proxy_info
        session = SessionState(
            name=name,
            token=info.token,
            url=info.url,
            endpoint=a.endpoint,
            token_expires_at=info.expires_at(),
            variant=getattr(a.variant, "name", str(a.variant)),
            accelerator=getattr(a.accelerator, "name", str(a.accelerator)),
            machine_shape=getattr(a.machine_shape, "name", str(a.machine_shape)),
        )
        state.store.add(session)
        existing_names.add(name)
        adopted_count += 1
        print(
            f"[colab-adopt] Adopted '{name}' -> {a.endpoint} "
            f"({_hardware_label(a)} / {_shape_label(a)} / {session.variant})"
        )
        print(
            f"  Next: colab-adopt region {name}   |   colab ssh -s {name}   |   colab stop -s {name}"
        )

    return 0 if adopted_count > 0 else 1


def _find_colab_bin() -> str:
    sibling = Path(sys.executable).resolve().parent / "colab"
    if sibling.is_file() and os.access(sibling, os.X_OK):
        return str(sibling)
    found = shutil.which("colab")
    if found:
        return found
    print("Error: `colab` CLI binary not found on PATH or alongside Python.", file=sys.stderr)
    raise SystemExit(1)


_REGION_PROBE_PY = r"""
import json, subprocess, urllib.request

out = {"gpu": None, "cpu": None, "ram": None, "ip_info": None, "error": None}
try:
    out["gpu"] = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"],
        text=True,
        stderr=subprocess.DEVNULL,
    ).strip()
except Exception:
    out["gpu"] = "N/A"

try:
    out["cpu"] = subprocess.check_output(["nproc"], text=True).strip()
    mem_line = subprocess.check_output(["free", "-h"], text=True).splitlines()[1].split()
    out["ram"] = mem_line[1] if len(mem_line) > 1 else None
except Exception:
    pass

for url in ("https://ipinfo.io/json", "http://ip-api.com/json"):
    try:
        with urllib.request.urlopen(url, timeout=8) as r:
            d = json.loads(r.read().decode())
        if "ip" in d:
            out["ip_info"] = {
                "ip": d.get("ip"),
                "city": d.get("city"),
                "region": d.get("region"),
                "country": d.get("country"),
                "org": d.get("org"),
                "timezone": d.get("timezone"),
            }
            break
        if "query" in d:
            out["ip_info"] = {
                "ip": d.get("query"),
                "city": d.get("city"),
                "region": d.get("regionName"),
                "country": d.get("countryCode"),
                "org": d.get("org") or d.get("isp"),
                "timezone": d.get("timezone"),
            }
            break
    except Exception as e:
        out["error"] = str(e)

print("COLAB_REGION_JSON:" + json.dumps(out, ensure_ascii=False))
""".strip()


def cmd_region(args: argparse.Namespace) -> int:
    _state, local_sessions, assignments, ep_to_name = _load_state()
    if not assignments:
        print("[colab-adopt] No active sessions found on server.")
        return 1

    active_eps = {a.endpoint: a for a in assignments}
    adopted_active = [
        (name, active_eps[s.endpoint])
        for name, s in local_sessions.items()
        if s.endpoint in active_eps
    ]

    targets: List[Tuple[str, object]] = []
    if args.all:
        targets = adopted_active
    elif args.target:
        if args.target in local_sessions and local_sessions[args.target].endpoint in active_eps:
            targets = [(args.target, active_eps[local_sessions[args.target].endpoint])]
        else:
            matches = [
                a for a in assignments
                if a.endpoint == args.target or a.endpoint.startswith(args.target)
            ]
            if not matches:
                print(f"[colab-adopt] Session/endpoint not found: {args.target}", file=sys.stderr)
                return 1
            if len(matches) > 1:
                print(
                    f"[colab-adopt] Ambiguous target '{args.target}': {[m.endpoint for m in matches]}",
                    file=sys.stderr,
                )
                return 1
            a = matches[0]
            local_name = ep_to_name.get(a.endpoint)
            if not local_name:
                print(
                    f"[colab-adopt] Endpoint {a.endpoint} is not adopted yet. "
                    f"Run `colab-adopt adopt {a.endpoint}` first.",
                    file=sys.stderr,
                )
                return 1
            targets = [(local_name, a)]
    else:
        if len(adopted_active) == 1:
            targets = adopted_active
        elif len(adopted_active) > 1:
            print("[colab-adopt] Multiple adopted sessions found; pass a session name or `--all`:")
            for name, a in adopted_active:
                print(f"  - {name}  ({a.endpoint}, {_hardware_label(a)})")
            return 1
        else:
            print(
                "[colab-adopt] No adopted active sessions found. "
                "Run `colab-adopt adopt` first, or `colab-adopt list` to inspect."
            )
            return 1

    if not targets:
        print("[colab-adopt] No adopted active sessions to probe.")
        return 1

    colab_bin = _find_colab_bin()
    results = []
    rc = 0
    for name, a in targets:
        proc = subprocess.run(
            [colab_bin, "exec", "-s", name],
            input=_REGION_PROBE_PY,
            text=True,
            capture_output=True,
            timeout=60,
        )
        payload = None
        for line in proc.stdout.splitlines():
            if line.startswith("COLAB_REGION_JSON:"):
                payload = json.loads(line.split("COLAB_REGION_JSON:", 1)[1])
                break
        if proc.returncode != 0 or payload is None:
            rc = 1
            err = (proc.stderr or proc.stdout).strip()
            print(f"[colab-adopt] Failed to probe '{name}' ({a.endpoint}): {err}", file=sys.stderr)
            continue

        item = {
            "name": name,
            "endpoint": a.endpoint,
            "hardware": _hardware_label(a),
            "shape": _shape_label(a),
            **payload,
        }
        results.append(item)

        if not args.json:
            ip_info = payload.get("ip_info") or {}
            loc_parts = [p for p in (ip_info.get("city"), ip_info.get("region"), ip_info.get("country")) if p]
            loc = ", ".join(loc_parts) if loc_parts else "unknown"
            print(f"[{name}] {a.endpoint} ({_hardware_label(a)} / {_shape_label(a)})")
            print(f"  GPU : {payload.get('gpu')}")
            print(f"  Host: {payload.get('cpu') or '?'} vCPU | {payload.get('ram') or '?'} RAM")
            print(
                f"  IP  : {ip_info.get('ip', 'unknown')} | {loc} | "
                f"{ip_info.get('timezone', '?')} ({ip_info.get('org', '?')})"
            )

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    return rc


def cmd_unassign(args: argparse.Namespace) -> int:
    state, local_sessions, assignments, ep_to_name = _load_state()
    if not assignments:
        print("[colab-adopt] No active sessions found on server.")
        return 0

    targets = []
    if args.all_web_gpu:
        targets = [a for a in assignments if a.endpoint not in ep_to_name and _is_gpu_or_tpu(a)]
    elif args.all_unadopted:
        targets = [a for a in assignments if a.endpoint not in ep_to_name]
    elif args.target:
        if args.target in local_sessions:
            ep = local_sessions[args.target].endpoint
            targets = [a for a in assignments if a.endpoint == ep]
        else:
            targets = [a for a in assignments if a.endpoint == args.target or a.endpoint.startswith(args.target)]
        if not targets:
            print(f"[colab-adopt] Target not found: {args.target}", file=sys.stderr)
            return 1
        if len(targets) > 1:
            print(f"[colab-adopt] Ambiguous target '{args.target}': {[t.endpoint for t in targets]}", file=sys.stderr)
            return 1
    else:
        print("[colab-adopt] Specify an endpoint/name, or pass --all-web-gpu / --all-unadopted.", file=sys.stderr)
        return 2

    if not targets:
        print("[colab-adopt] No matching sessions to unassign.")
        return 0

    if not args.yes:
        print("[colab-adopt] Sessions to unassign:")
        for a in targets:
            print(
                f"  - {a.endpoint} ({_hardware_label(a)} / {_shape_label(a)}, "
                f"local={ep_to_name.get(a.endpoint, '[?] web')})"
            )
        ans = input("Proceed with unassigning these runtime(s)? [y/N]: ").strip().lower()
        if ans not in ("y", "yes"):
            print("[colab-adopt] Cancelled.")
            return 0

    for a in targets:
        state.client.unassign(a.endpoint)
        local_name = ep_to_name.get(a.endpoint)
        if local_name:
            state.prune_session(local_name)
        print(f"[colab-adopt] Unassigned {a.endpoint} ({_hardware_label(a)} / {_shape_label(a)})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="colab-adopt",
        description="Adopt browser-opened Google Colab [?] runtimes into google-colab-cli or cleanly unassign them.",
    )
    p.add_argument(
        "--profile-home",
        default=None,
        help="Optional isolated HOME directory for multi-account setups (sets HOME, XDG_CONFIG_HOME, XDG_DATA_HOME).",
    )
    sub = p.add_subparsers(dest="command")

    sub.add_parser("list", help="List all server-side Colab sessions (including [?] web runtimes).")

    p_adopt = sub.add_parser("adopt", help="Adopt a browser-opened [?] runtime into local colab-cli sessions.json.")
    p_adopt.add_argument("endpoint", nargs="?", default=None, help="Endpoint ID (or unique prefix). Auto-selects if omitted.")
    p_adopt.add_argument("-n", "--name", default=None, help="Local session name to bind (default: auto, e.g. g4, a100, l4).")
    p_adopt.add_argument("--gpu-only", action="store_true", help="Only consider GPU/TPU runtimes.")
    p_adopt.add_argument("--all", action="store_true", help="Adopt all unadopted runtimes.")
    p_adopt.add_argument("-f", "--force", action="store_true", help="Overwrite existing local binding if present.")

    p_un = sub.add_parser("unassign", help="Terminate/unassign a [?] web runtime or named session to stop CU billing.")
    p_un.add_argument("target", nargs="?", default=None, help="Endpoint ID (or unique prefix) or local session name.")
    p_un.add_argument("--all-web-gpu", action="store_true", help="Unassign all unadopted [?] web GPU/TPU runtimes.")
    p_un.add_argument("--all-unadopted", action="store_true", help="Unassign all unadopted [?] web runtimes (incl. CPU).")
    p_un.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt.")

    p_reg = sub.add_parser("region", help="Probe GPU specs and egress IP/region of an adopted Colab runtime.")
    p_reg.add_argument("target", nargs="?", default=None, help="Local session name or endpoint prefix (auto-selects if only 1).")
    p_reg.add_argument("--all", action="store_true", help="Probe all active adopted sessions.")
    p_reg.add_argument("--json", action="store_true", help="Output probe result as JSON.")

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    _apply_profile_env(args.profile_home)

    cmd = args.command or "list"
    if cmd == "list":
        return cmd_list(args)
    if cmd == "adopt":
        return cmd_adopt(args)
    if cmd == "unassign":
        return cmd_unassign(args)
    if cmd == "region":
        return cmd_region(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
