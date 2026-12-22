"""Plan first. Build approved cuts, or reconcile a Premiere FCP XML export."""

import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

import boards
import captions
import cutplan
import media
import premiere
import radio
from media import load, save, require


def cli():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument(
        "command",
        nargs="?",
        default="plan",
        choices=["plan", "build", "sync-manual", "boards", "activate-di"],
    )
    p.add_argument("--project-dir", type=Path, required=True)
    g = p.add_argument_group("plan")
    g.add_argument("--mode", choices=["music", "dialogue"], help="auto: external audio means music")
    g.add_argument("--sources", help="subdirectory to scan, relative to project")
    g.add_argument("--audio", help="master music or dialogue recording, relative path or 'none'")
    g.add_argument("--fps", help="default first source rate, e.g. 24, 30000/1001")
    g.add_argument("--size", help="sequence WxH (default first source)")
    g.add_argument("--duration", type=float, help="target in seconds")
    g.add_argument("--trim", type=float, help="trim each edge in seconds (default 0.2)")
    g.add_argument("--replan", action="store_true", help="archive existing draft and plan again")
    p.add_argument("--approve", action="store_true", help="build this reviewed cut_sheet.csv")
    p.add_argument("--base", help="approved base version e.g. v001 (default latest complete)")
    p.add_argument("--xml", type=Path, help="sync-manual: FCP 7 XML exported by Premiere")
    p.add_argument(
        "--captions", type=Path, help="sync-manual: use corrected wording from matching ASS/SRT"
    )
    p.add_argument("--preview", type=Path, help="boards: frame-exact rendered master")
    p.add_argument("--prproj", type=Path, help="activate-di: saved Premiere project")
    return p.parse_args()


def new_dir(parent, prefix):
    n = max(
        (int(p.name[len(prefix) :]) for p in parent.iterdir() if re.fullmatch(prefix + r"\d+", p.name)),
        default=0,
    )
    out = parent / f"{prefix}{n + 1:03}"
    out.mkdir()
    return out


def version(work, name):
    valid = [
        p
        for p in work.glob("v*")
        if re.fullmatch(r"v\d+", p.name)
        and (p / "manifest.json").is_file()
        and (name is None or p.name == name)
    ]
    require(valid, "No completed base version. Build an approved sheet first or check --base.")
    return max(valid, key=lambda p: int(p.name[1:]))


def sheet(path, cuts):
    media.csv_out(path / "cut_sheet.csv", cuts, cutplan.FIELDS)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_options(args):
    groups = {
        "plan": ("mode", "sources", "audio", "fps", "size", "duration", "trim", "replan"),
        "build": ("approve",),
        "sync-manual": ("base", "xml", "captions"),
        "boards": ("base", "preview"),
        "activate-di": ("prproj",),
    }
    for arg in set(sum(groups.values(), ())) - set(groups[args.command]):
        value = getattr(args, arg)
        require(value is None or value is False, f"--{arg} does not apply to {args.command}")


def run(args):
    check_options(args)
    root = args.project_dir.expanduser().resolve()
    require(root.is_dir(), "Project directory must exist")
    work = root / media.OUTPUT
    work.mkdir(exist_ok=True)
    require(work.resolve().parent == root, "Output must stay inside project")
    if args.command == "activate-di":
        import native

        require(args.prproj, "Specify --prproj <saved project>")
        print(native.activate(root / args.prproj))
        return
    if args.command == "plan":
        draft = [work / f for f in ("plan.json", "cut_sheet.csv", "analysis.json", "audio_sheet.csv")]
        require(
            args.replan or not any(p.exists() for p in draft),
            "Existing draft. Review cut_sheet.csv, or use --replan to archive it.",
        )
        args.sources = args.sources or "."
        args.trim = 0.2 if args.trim is None else args.trim
        cfg, cuts, analysis = cutplan.plan(root, args)
        cfg["radio"] = radio.edit(cfg, cuts, draft=True)
        if any(p.exists() for p in draft):
            previous = new_dir(work, "draft")
            for p in draft:
                if p.exists():
                    p.rename(previous / p.name)
        save(work / "plan.json", cfg)
        sheet(work, cuts)
        media.csv_out(work / "audio_sheet.csv", cfg["radio"], radio.FIELDS)
        save(work / "analysis.json", analysis)
        print(f"{cfg['mode']} | {len(cuts)} shots | {cfg['total']} frames @ {cfg['fps']:g} fps")
        for message in cfg["warnings"]:
            print("Review:", message)
        print("Review before build:", work / "cut_sheet.csv")
        return
    if args.command == "build":
        require(args.approve, "Review cut_sheet.csv, then pass --approve with build.")
        cfg = load(work / "plan.json")
        cuts = cutplan.read_sheet(work / "cut_sheet.csv")
        require(media.markers(root) == cfg["markers"], "Markers changed. Run plan --replan.")
        cutplan.validate(root, cfg, cuts)
        cfg["radio"] = radio.edit(cfg, cuts)
        cfg["sheet_sha256"] = digest(work / "cut_sheet.csv")
        out = new_dir(work, "v")
        doc = premiere.assemble(root, out, cfg, cuts)
    else:
        base = version(work, args.base)
        cfg = load(base / "manifest.json")
        cuts = cfg.pop("cuts")
        if args.command == "boards":
            cutplan.validate(root, cfg, cuts, manual=True)
            out = new_dir(base, "qc")
            boards.generate(root, out, cfg["fps"], cuts, root / args.preview if args.preview else None)
            print(out)
            return
        import sync

        require(args.xml, "Specify --xml <manual export.xml>")
        doc, cuts, changes = sync.reconcile(root, root / args.xml, cfg, cuts)
        if args.captions:
            captions.import_text(root / args.captions, cfg, doc)
            changes["caption_source"] = str(args.captions)
        cfg["base"] = base.name
        cfg["manual_sha256"] = digest(root / args.xml)
        out = new_dir(work, "v")
        save(out / "sync_report.json", changes)
        sync.copy_assets(doc, base, out)
    sheet(out, cuts)
    media.csv_out(out / "audio_sheet.csv", cfg["radio"], radio.FIELDS)
    captions.write(out, cfg)
    premiere.write_xml(doc, out / "timeline.xml")
    boards.generate(root, out, cfg["fps"], cuts)
    cfg["cuts"] = cuts
    cfg["xml_sha256"] = digest(out / "timeline.xml")
    save(out / "manifest.json", cfg)  # commit marker, written only after QC succeeds
    print(f"{len(cuts)} shots, {len(cuts) - 1} boundaries | {out}")
    print("Premiere XML:", out / "timeline.xml")


if __name__ == "__main__":
    # A piped console on a legacy code page may be unable to print the project path.
    # Escape it, as stderr already does, instead of failing after the work is written.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        run(cli())
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        ET.ParseError,
        subprocess.CalledProcessError,
    ) as exc:
        print(f"ai-cut-editor: {exc}", file=sys.stderr)
        sys.exit(2)
