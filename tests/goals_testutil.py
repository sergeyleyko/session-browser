"""Shared by the goal tests: the package has no built-in side rules, so a test names its own folders."""
import json

RULES = [["D:/work", "work"], ["D:/personal", "personal"]]


def write_rules(store, rules=RULES):
    with open(store.config_path, "wb") as f:
        f.write(json.dumps({"side_rules": rules}).encode("utf-8"))
    return store
