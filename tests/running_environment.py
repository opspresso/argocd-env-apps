"""Render normal operation explicitly, independent of an environment's maintenance state."""
from pathlib import Path
from jinja2 import Environment, FileSystemLoader, StrictUndefined
import yaml

ROOT = Path(__file__).resolve().parents[1]


def running_values(chart, platform, **changes):
    """The generated cluster values of the demo cluster; changes replace keys of its env file."""
    env = yaml.safe_load((ROOT / "env" / f"{platform}-demo.yaml").read_text())
    # Every <service>_maintenance switch stops one service. Reset all of them, not a list, so that a new service's
    # switch cannot make the capacity and placement tests read the stopped release.
    for key in env:
        if key.endswith("_maintenance"):
            env[key] = False
    env.update(changes)
    jinja = Environment(loader=FileSystemLoader(ROOT / "charts" / chart), undefined=StrictUndefined)
    return jinja.get_template("values-template.yaml.j2").render(env)
