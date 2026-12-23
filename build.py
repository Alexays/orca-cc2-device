"""Write dist/cc2_device.py: plugin.py with page.html inside. Usage: python3 build.py"""

from pathlib import Path

HERE = Path(__file__).resolve().parent


def build(page: str) -> str:
    source = (HERE / "plugin.py").read_text(encoding="utf-8")
    slot = '\nPAGE = ""\n'
    if source.count(slot) != 1:
        raise SystemExit('plugin.py must hold exactly one line: PAGE = ""')
    return source.replace(slot, f"\nPAGE = {ascii(page)}\n")


if __name__ == "__main__":
    plugin = build((HERE / "page.html").read_text(encoding="utf-8"))
    dist = HERE / "dist"
    dist.mkdir(exist_ok=True)
    (dist / "cc2_device.py").write_bytes(plugin.encode())
