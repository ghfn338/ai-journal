"""Build the installable AI Journal ZIP after installing the locked SDK with npm ci."""
import argparse
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

REPOSITORY = Path(__file__).resolve().parents[1]
TOP_LEVEL = ("obsidian/main.js", "obsidian/manifest.json", "obsidian/styles.css", "LICENSE")
WORKER = ("obsidian/auth.mjs", "obsidian/real_worker.mjs", "obsidian/worker.mjs",
          "obsidian/summary.py", "obsidian/preview.py", "obsidian/python_runtime.mjs",
          "obsidian/runtime_setup.cjs", "obsidian/runtime_setup.ps1", "research/siwc_transport.mjs",
          ".agents/skills/ai-journal/SKILL.md")


def plugin_files():
    for relative in TOP_LEVEL:
        yield REPOSITORY / relative, Path(relative).name
    sdk = REPOSITORY / "research/node_modules/openai"
    lock = json.loads((REPOSITORY / "research/package-lock.json").read_bytes())
    expected = lock["packages"]["node_modules/openai"]["version"]
    try:
        installed = json.loads((sdk / "package.json").read_bytes())
    except FileNotFoundError as error:
        raise ValueError("Install the locked SDK using npm ci in research before building.") from error
    if installed.get("name") != "openai" or installed.get("version") != expected:
        raise ValueError("Installed SDK version differs from the lock file.")
    sources = [*(REPOSITORY / "ai_journal").glob("*.py"),
               *(REPOSITORY / file for file in WORKER), *sdk.rglob("*")]
    for file in sorted(sources):
        if file.is_symlink() or file.is_junction():
            raise ValueError("Packaging does not follow linked dependencies.")
        if file.is_file():
            yield file, "bundle/" + file.relative_to(REPOSITORY).as_posix()


def assemble(destination):
    entries = list(plugin_files())
    destination.mkdir(parents=True)
    for source, relative in entries:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new ZIP archive")
    args = parser.parse_args()
    files = list(plugin_files())
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with ZipFile(args.output, "x") as archive:
        for file, relative in files:
            info = ZipInfo(f"ai-journal/{relative}", (2026, 1, 1, 0, 0, 0))
            archive.writestr(info, file.read_bytes(), compress_type=ZIP_DEFLATED)
    print(args.output)


if __name__ == "__main__":
    main()
