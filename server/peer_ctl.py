#!/usr/bin/env python3
"""CLI helper to manage federated remote peers in nodes.json cleanly."""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from store import get_nodes_config_path, load_nodes_config


def save_cfg(cfg: dict[str, Any], data_dir: str | None = None) -> Path:
    p = get_nodes_config_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return p


def probe_peer(url: str, token: str) -> tuple[bool, str, int]:
    base = url.rstrip("/")
    headers = {"X-Task-Inbox-Peer": "1"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{base}/api/health", headers=headers, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    t0 = time.perf_counter()
    try:
        with opener.open(req, timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            ms = int((time.perf_counter() - t0) * 1000)
            return True, f"{data.get('node_name', '?')} ({data.get('platform', '?')} v{data.get('version', '?')})", ms
    except Exception as exc:
        ms = int((time.perf_counter() - t0) * 1000)
        return False, str(exc), ms


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage Task Inbox federated peer nodes")
    parser.add_argument("--data_dir", default="")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_add = sub.add_parser("add", help="Add or update a remote peer node")
    p_add.add_argument("--id", required=True, help="Short unique node ID (e.g. win)")
    p_add.add_argument("--name", required=True, help="Display name (e.g. Windows)")
    p_add.add_argument("--url", required=True, help="Peer HTTP URL (e.g. http://100.x.y.z:18499)")
    p_add.add_argument("--token", required=True, help="Bearer token printed by the remote node installer")
    p_add.add_argument("--remote-apps", default="Windows App,RustDesk", help="Comma-separated remote desktop apps by priority")
    p_add.add_argument("--skip-check", action="store_true", help="Save even if peer is currently offline")

    p_rm = sub.add_parser("remove", help="Remove a remote peer node")
    p_rm.add_argument("--id", required=True)

    p_self = sub.add_parser("set-self", help="Rename local node")
    p_self.add_argument("--name", required=True)

    sub.add_parser("list", help="List configured peers and test connectivity")

    args = parser.parse_args()
    data_dir = args.data_dir or None
    cfg = load_nodes_config(data_dir)

    if args.cmd == "add":
        url = args.url.rstrip("/")
        ok, info, ms = probe_peer(url, args.token)
        if ok:
            print(f"[OK] Connected to {url} ({ms}ms): {info}")
        else:
            print(f"[WARN] Could not reach {url}: {info}")
            if not args.skip_check:
                print("Tip: ensure the remote node is running and Tailscale is connected, or pass --skip-check.")
                return 1

        apps = [a.strip() for a in args.remote_apps.split(",") if a.strip()] or ["Windows App", "RustDesk"]
        peers = [p for p in cfg["peers"] if p.get("id") != args.id]
        peers.append({
            "id": args.id,
            "name": args.name,
            "url": url,
            "token": args.token,
            "remote_apps": apps,
        })
        cfg["peers"] = peers
        path = save_cfg(cfg, data_dir)
        print(f"[SAVED] Peer '{args.id}' ({args.name}) written to {path}")
        return 0

    if args.cmd == "remove":
        before = len(cfg["peers"])
        cfg["peers"] = [p for p in cfg["peers"] if p.get("id") != args.id]
        path = save_cfg(cfg, data_dir)
        if len(cfg["peers"]) < before:
            print(f"[REMOVED] Peer '{args.id}' removed from {path}")
        else:
            print(f"[INFO] Peer '{args.id}' not found in {path}")
        return 0

    if args.cmd == "set-self":
        cfg["self_name"] = args.name.strip()
        path = save_cfg(cfg, data_dir)
        print(f"[SAVED] Local node name set to '{cfg['self_name']}' in {path}")
        return 0

    if args.cmd == "list":
        print(f"Local node: {cfg['self_name']} (id=local)")
        if not cfg["peers"]:
            print("No remote peers configured (running in standalone single-machine mode).")
            return 0
        for p in cfg["peers"]:
            ok, info, ms = probe_peer(p["url"], p.get("token", ""))
            status = f"ONLINE ({ms}ms, {info})" if ok else f"OFFLINE ({info})"
            print(f"  - {p['id']} [{p.get('name', p['id'])}] {p['url']}  apps={p.get('remote_apps', [])}  -> {status}")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
