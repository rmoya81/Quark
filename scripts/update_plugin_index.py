"""Writes the sha256 of each plugin file into plugins/index.json. Run it after changing a plugin
in plugins/; tests/test_plugin_index.py fails while the index and the files disagree."""

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "plugins" / "index.json"


def main() -> None:
    data = json.loads(INDEX.read_text(encoding="utf-8"))
    for entry in data["plugins"]:
        if entry.get("file"):
            digest = hashlib.sha256((INDEX.parent / entry["file"]).read_bytes()).hexdigest()
            if entry.get("sha256") != digest:
                print(f"{entry['name']}: {digest}")
            entry["sha256"] = digest
    INDEX.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
