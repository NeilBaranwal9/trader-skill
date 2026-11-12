"""Synchronize standalone helper copies from trader-alerts; --check is read only."""
import argparse
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    source = root / "trader-alerts" / "trader_india_utils.py"
    payload = source.read_bytes()
    mismatches = []
    for skill in sorted(root.glob("trader-*")):
        if not (skill / "SKILL.md").is_file():
            continue
        target = skill / source.name
        if not target.exists() or target.read_bytes() != payload:
            mismatches.append(skill.name)
            if not args.check:
                target.write_bytes(payload)
    if args.check and mismatches:
        print("Out of sync: " + ", ".join(mismatches))
        return 1
    print("Shared helper copies are synchronized.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
