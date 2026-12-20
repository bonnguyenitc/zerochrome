#!/usr/bin/env python3
"""CLI for canonical Scene IR validation, compilation to .rscene, and .rscene import."""
from __future__ import annotations
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import scene_ir as si  # noqa: E402


def _read_input(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _write_atomic(path: str, text: str) -> None:
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _print_diags(diags: list[dict], fmt: str, valid: bool) -> None:
    if fmt == "json":
        json.dump({"valid": valid, "diagnostics": diags}, sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        for d in diags:
            sev = d["severity"]
            line = f"{d['file']}:{d['line']}:{d['col']}: {sev}[{d['code']}]: {d['message']} (at {d['path'] or '/'})"
            sys.stderr.write(line + "\n")
            fx = d.get("fix_it")
            if fx:
                sys.stderr.write(f"    fix-it: {json.dumps(fx, sort_keys=True)}\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="scene-ir", description="Canonical Scene IR tools (rattle-scene-ir/1)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    pv = sub.add_parser("validate", help="Validate a Scene IR JSON file")
    pv.add_argument("input")
    pv.add_argument("--asset-root", default=None)
    pv.add_argument("--max-pixels", type=int, default=si.DEFAULT_MAX_PIXELS)
    pv.add_argument("--format", choices=["json", "text"], default="json")

    pc = sub.add_parser("compile", help="Compile Scene IR JSON to native .rscene")
    pc.add_argument("input")
    pc.add_argument("--out", required=True, help="Output .rscene path (or - for stdout)")
    pc.add_argument("--asset-root", default=None)
    pc.add_argument("--max-pixels", type=int, default=si.DEFAULT_MAX_PIXELS)
    pc.add_argument("--include-render", action="store_true")
    pc.add_argument("--format", choices=["json", "text"], default="text")

    pr = sub.add_parser("from-rscene", help="Convert .rscene to Scene IR JSON")
    pr.add_argument("input")
    pr.add_argument("--out", default="-")
    pr.add_argument("--id", default=None)

    pf = sub.add_parser("fix", help="Apply deterministic fix_it suggestions and write fixed IR")
    pf.add_argument("input")
    pf.add_argument("--out", default="-")

    args = ap.parse_args(argv)

    if args.cmd == "from-rscene":
        text = _read_input(args.input)
        ir = si.rscene_to_ir(text, source_name=args.input)
        if args.id:
            ir["id"] = args.id
        out_text = json.dumps(ir, indent=2) + "\n"
        if args.out == "-":
            sys.stdout.write(out_text)
        else:
            _write_atomic(args.out, out_text)
        return 0

    raw = _read_input(args.input)
    if args.cmd == "fix":
        try:
            doc, _ = si.parse_json_with_positions(raw)
        except si.JsonSyntaxFailure:
            doc = json.loads(raw)
        fixed, applied = si.fix_all_diagnostics(doc)
        out_text = json.dumps(fixed, indent=2) + "\n"
        if args.out == "-":
            sys.stdout.write(out_text)
        else:
            _write_atomic(args.out, out_text)
        rem = [d for d in si.validate_ir(fixed) if d["severity"] == "error"]
        return 0 if not rem else 1

    try:
        doc, pos_map = si.parse_json_with_positions(raw)
    except si.JsonSyntaxFailure as e:
        d = {"file": args.input, "line": e.line, "col": e.col, "code": "ERR_JSON_PARSE",
             "severity": "error", "message": str(e), "path": "", "fix_it": None}
        _print_diags([d], args.format, False)
        return 1

    diags = si.validate_ir(doc, pos_map=pos_map, source_name=args.input,
                           asset_root=args.asset_root, max_pixels=args.max_pixels)
    errs = [d for d in diags if d["severity"] == "error"]
    if args.cmd == "validate":
        _print_diags(diags, args.format, not errs)
        return 1 if errs else 0

    # compile
    if errs:
        _print_diags(diags, args.format, False)
        return 1
    try:
        rscene_text, wdiags, meta = si.ir_to_rscene(doc, include_render=args.include_render,
                                                    asset_root=args.asset_root, max_pixels=args.max_pixels)
    except ValueError as e:
        _print_diags(getattr(e, "diagnostics", []), args.format, False)
        return 1
    if args.out == "-":
        sys.stdout.write(rscene_text)
    else:
        _write_atomic(args.out, rscene_text)
        meta["out"] = args.out
    if args.format == "json":
        print(json.dumps({"compiled": True, "meta": meta, "diagnostics": wdiags}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
