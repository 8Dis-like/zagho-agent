"""Create a private Cloud pilot config from runtime-supplied LPRM routing."""

import argparse
import json
import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from habit_agent.config import example_configuration
from habit_agent.memory import validate_month


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state_dir", type=Path)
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
    try:
        with target.open("x", encoding="utf-8") as output:
            output.write(content)
    except FileExistsError:
        if target.is_symlink() or target.read_text(encoding="utf-8") != content:
            parser.error("The target config already differs. Use a separate pilot state directory.")
    print(target)


if __name__ == "__main__":
    main()
