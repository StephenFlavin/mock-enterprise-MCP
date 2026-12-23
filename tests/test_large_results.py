"""MOCKMCP_MIN_ROWS and MOCKMCP_LATENCY_MS: off by default, and neither changes what a tool says about itself."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
CODE = """
import json, time
from mockmcp.server import Engine
e = Engine(["ims", "mdm"])
t = time.time()
sql, _ = e.call("ims", "get_inventory_cover_by_item", {})
took = time.time() - t
sel, _ = e.call("mdm", "search_products", {})
few, _ = e.call("mdm", "search_products", {"limit": 5})
schemas = [t.model_dump(mode="json") for s in ("ims", "mdm") for t in e.mcp_tools(s)]
print(json.dumps({"sql": sql.count("\\n"), "select": sel.count("\\n"), "asked": few.count("\\n"), "head": sel.split("\\n")[0],
                  "took": took, "schemas": schemas}))
"""


def run(**env):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("MOCKMCP_")}
    p = subprocess.run([sys.executable, "-c", CODE], cwd=ROOT, env=clean | env, capture_output=True, text=True, check=True)
    return json.loads(p.stdout)


def test_large_results_lift_the_limits_only_when_asked():
    usual, large = run(), run(MOCKMCP_MIN_ROWS="5000", MOCKMCP_LATENCY_MS="300")
    assert usual["sql"] < 250 and "Showing" in usual["head"]
    assert large["sql"] > 800 and large["select"] > 800 and "Showing" not in large["head"]
    assert usual["asked"] == large["asked"], "a limit the caller chose stands"
    assert large["took"] >= 0.3
    assert usual["schemas"] == large["schemas"], "a changed schema would tell the model (and trip the gateway's lock)"
