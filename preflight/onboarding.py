"""Validate service registrations, render deployment values, or check a live target."""

import argparse
import json
import os
from pathlib import Path

import httpx
import yaml

from preflight.config import Settings
from preflight.live.targets import TargetConfig, configured_targets
from preflight.schemas import TargetCheck


def registrations(paths: list[Path]) -> list[dict]:
    items = []
    for path in paths:
        data = yaml.safe_load(path.read_text("utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"{path}: expected a service mapping")
        items.append(
            TargetConfig.model_validate({"observe_only": True, **data}).model_dump(
                mode="json", exclude_none=True
            )
        )
    configured_targets(Settings(_env_file=None, rollout_targets=items))
    return items


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    config = commands.add_parser("render")
    config.add_argument("files", nargs="+", type=Path)
    config.add_argument("--format", choices=("helm", "json"), default="helm")
    check = commands.add_parser("check")
    check.add_argument("url")
    check.add_argument("namespace")
    check.add_argument("service")
    args = parser.parse_args()
    try:
        if args.command == "render":
            items = registrations(args.files)
            if args.format == "json":
                print(json.dumps(items, ensure_ascii=True))
            else:
                print(
                    yaml.safe_dump({"targets": items}, sort_keys=False, allow_unicode=True), end=""
                )
            return
        token = os.environ.get("PREFLIGHT_CHECK_TOKEN")
        response = httpx.get(
            f"{args.url.rstrip('/')}/api/v1/targets/{args.namespace}/{args.service}/checks",
            headers={"Authorization": f"Bearer {token}"} if token else {},
            timeout=20,
        )
        response.raise_for_status()
        checks = [TargetCheck.model_validate(item) for item in response.json()]
        print(json.dumps([item.model_dump() for item in checks], ensure_ascii=False, indent=2))
    except (OSError, ValueError, httpx.HTTPError, yaml.YAMLError) as error:
        parser.exit(1, f"{error}\n")
    if not checks or any(item.status != "passed" for item in checks):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
