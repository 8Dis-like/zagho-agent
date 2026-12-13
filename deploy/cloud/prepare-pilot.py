"""Create a private Cloud pilot config from runtime-supplied LPRM routing."""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from habit_agent.config import example_configuration
from habit_agent.memory import validate_month


def can_extend(previous: dict, config: dict) -> bool:
    """Allow a scheduled worker to add tabs without replacing its workbook or existing routes."""
    try:
        old = previous["sheet"]["daily_grid"]["monthly_sheet_ids"]
        new = config["sheet"]["daily_grid"]["monthly_sheet_ids"]
        if not old or not old.items() <= new.items() or len(set(new.values())) != len(new):
            return False
        if previous["sheet"]["sheet_id"] not in old.values():
            return False
        previous["sheet"]["daily_grid"]["monthly_sheet_ids"] = new
        previous["sheet"]["sheet_id"] = config["sheet"]["sheet_id"]
        return previous == config
    except (AttributeError, KeyError, TypeError):
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state_dir", type=Path)
    parser.add_argument("--extend-months", action="store_true",
                        help="Allow only additive monthly routes under the scheduled trial lock.")
    args = parser.parse_args()

    try:
        routing = json.loads(os.environ["ZAGHO_LPRM_ROUTING"])
        token = routing["spreadsheet_token"]
        sheets = {validate_month(month): tab for month, tab in routing["monthly_sheet_ids"].items()}
        if not isinstance(token, str) or not token.strip() or not sheets:
            raise ValueError("Incomplete routing")
        if any(not isinstance(tab, str) or not tab.strip() for tab in sheets.values()):
            raise ValueError("Invalid tab IDs")
    except (AttributeError, KeyError, TypeError, ValueError):
        parser.error("Set ZAGHO_LPRM_ROUTING to JSON with spreadsheet_token and monthly_sheet_ids.")

    config = example_configuration()
    config["sheet"].update(
        enabled=True,
        app_token_flow="tenant_internal",
        spreadsheet_token=token,
        sheet_id=next(iter(sheets.values())),
    )
    config["sheet"]["daily_grid"]["monthly_sheet_ids"] = sheets
    config["monitor"].update(enabled=True, event_webhook_enabled=False)

    state_dir = args.state_dir.resolve()
    os.umask(0o077)
    state_dir.mkdir(parents=True, exist_ok=True)
    target = state_dir / "habit-agent.json"
    content = json.dumps(config, ensure_ascii=False, indent=2) + "\n"
    if target.is_symlink():
        parser.error("Refusing a symlink for the private pilot config.")
    if args.extend_months:
        # The scheduled caller holds an exclusive lock. An interruption while
        # writing must leave either the previous complete config or the new one.
        if len(set(sheets.values())) != len(sheets):
            parser.error("Each month needs a separate tab.")
        if target.exists():
            previous = json.loads(target.read_text(encoding="utf-8"))
            if previous == config:
                print(target)
                return
            if not can_extend(previous, config):
                parser.error("Only new months on this workbook may be added to the same trial ledger.")
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=state_dir, delete=False) as tmp:
            tmp.write(content)
        Path(tmp.name).replace(target)
    else:
        try:
            with target.open("x", encoding="utf-8") as output:
                output.write(content)
        except FileExistsError:
            if target.is_symlink() or target.read_text(encoding="utf-8") != content:
                parser.error("The target config already differs. Use a separate pilot state directory.")
    print(target)


if __name__ == "__main__":
    main()
