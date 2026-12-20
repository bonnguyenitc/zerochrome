#!/usr/bin/env python3
"""Master AnTT proof checker across specs/ and all specs_p1 projects.

Runs `antt check --no-cache <project_src_dir>` for each project with its own antt-project.json
(so module resolution matches each project's manifest). Parses admitted / rejected / holes counts
from AntT summary output and asserts 0 rejected and 0 holes and >=1 admitted per project.

Usage:
  python3 check_all_anTT_proofs.py [--repo /home/antigravity/remotion-rattle] [--only <substring>]
      [--include-incomplete] [--timeout 300] [--out /tmp/p123_all_proofs_report.json]
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys
import time

ANTT = '/home/antigravity/rattle/antt/target/release/antt'

# Matches AntT summary lines like:
# "198 declaration(s) admitted, 0 rejected, 0 with holes" or "198 declaration(s) admitted, 0 rejected, 0 with holes; ..."
RE_SUMMARY = re.compile(
    r'(\d+)\s+declaration(?:\(s\)|s)?\s+admitted,\s*(\d+)\s+rejected,\s*(\d+)\s+with holes'
)


def find_projects(repo: str) -> list[dict]:
    projects = []
    main_ant = os.path.join(repo, 'specs', 'antt-project.json')
    main_src = os.path.join(repo, 'specs', 'src')
    if os.path.isfile(main_src + '/Lib.antt') or os.path.isdir(main_src):
        # specs/src has its own antt-project.json? Check specs/antt-project.json or specs/src/antt-project.json
        proj_file = main_ant if os.path.isfile(main_ant) else (os.path.join(main_src, 'antt-project.json') if os.path.isfile(os.path.join(main_src, 'antt-project.json')) else None)
        projects.append({'name': 'main_specs', 'src_dir': main_src, 'project_dir': proj_file and os.path.dirname(proj_file) or main_src})

    seen = {os.path.realpath(p['src_dir']) for p in projects}
    patterns = [
        os.path.join(repo, 'crates', '*', 'specs_p1', 'src'),
        os.path.join(repo, 'specs_p1', 'src'),
        os.path.join(repo, 'tools', '*', 'specs_p1', 'src'),
    ]
    for pat in patterns:
        for src_dir in sorted(glob.glob(pat)):
            if not os.path.isdir(src_dir):
                continue
            rp = os.path.realpath(src_dir)
            if rp in seen:
                continue
            if not glob.glob(os.path.join(src_dir, '*.antt')):
                continue
            seen.add(rp)
            proj_file = os.path.join(os.path.dirname(src_dir), 'antt-project.json')
            pdir = os.path.dirname(src_dir) if os.path.isfile(proj_file) else src_dir
            name = os.path.relpath(src_dir, repo)
            projects.append({'name': name, 'src_dir': src_dir, 'project_dir': pdir})
    return projects


def all_hole_fields_ok(out: str) -> bool:
    return all(int(x) == 0 for x in re.findall(r'(\d+)\s+with holes', out)) and all(int(x) == 0 for x in re.findall(r'(\d+)\s+rejected', out))


def run_one(p: dict, timeout: int) -> dict:
    t0 = time.time()
    env = dict(os.environ)
    # Run with cwd = project_dir when antt-project.json lives there, else pass src_dir absolute
    cwd = p['project_dir'] if os.path.isfile(os.path.join(p['project_dir'], 'antt-project.json')) else os.path.dirname(p['src_dir'])
    cmd = [ANTT, 'check', '--no-cache', p['src_dir']]
    try:
        r = subprocess.run(cmd, cwd=os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')), capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, env=env)
        out = r.stdout + '\n' + r.stderr
        rc = r.returncode
        timed_out = False
    except subprocess.TimeoutExpired as e:
        out = ((e.stdout or b'').decode(errors='replace') if isinstance(e.stdout, bytes) else (e.stdout or '')) + \
              ((e.stderr or b'').decode(errors='replace') if isinstance(e.stderr, bytes) else (e.stderr or ''))
        rc = -999
        timed_out = True
    lib_matches = re.findall(r'library checked together:\s*(\d+)\s+module\(s\),\s*(\d+)\s+declaration\(s\) admitted,\s*(\d+)\s+not', out)
    mod_matches = re.findall(r'declaration\(s\) admitted,\s*(\d+)\s+rejected,\s*(\d+)\s+with holes', out)
    all_hole_fields = [int(x) for x in re.findall(r'(\d+)\s+with holes', out)]
    all_rej_fields = [int(x) for x in re.findall(r'(\d+)\s+rejected', out)]
    if lib_matches:
        _, admitted, not_cnt = map(int, lib_matches[-1])
        rejected = sum(int(r) for r, _ in mod_matches) + (0 if not_cnt == 0 else not_cnt)
        holes = sum(all_hole_fields)
        mod_sum = sum(int(re.match(r'.*?:\s*(\d+)\s+declaration', line).group(1)) for line in out.splitlines() if re.match(r'.*?:\s*\d+\s+declaration\(s\) admitted,', line) and 'library' not in line)
        counts_consistent = (mod_sum == admitted or mod_sum == 0)
    elif mod_matches:
        admitted = None
        rejected = sum(int(r) for r, _ in mod_matches)
        holes = sum(all_hole_fields)
        counts_consistent = False
    else:
        admitted = rejected = holes = None
        counts_consistent = False
    ok = (not timed_out and rc == 0 and admitted is not None and admitted >= 1 and rejected == 0 and holes == 0 and counts_consistent and all_hole_fields_ok(out))
    return {
        'name': p['name'], 'src_dir': p['src_dir'], 'rc': rc, 'ok': ok, 'timed_out': timed_out,
        'admitted': admitted, 'rejected': rejected, 'holes': holes,
        'elapsed_s': round(time.time() - t0, 2), 'output_tail': out[-1200:],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--repo', default='/home/antigravity/remotion-rattle')
    ap.add_argument('--only', default=None, help='Substring filter on project name')
    ap.add_argument('--include-incomplete', action='store_true', help='Return rc=0 even if some projects fail (report only)')
    ap.add_argument('--timeout', type=int, default=300)
    ap.add_argument('--out', default='/tmp/p123_all_proofs_report.json')
    args = ap.parse_args()

    projects = find_projects(args.repo)
    if args.only:
        projects = [p for p in projects if args.only in p['name']]
    results = []
    for p in projects:
        res = run_one(p, args.timeout)
        results.append(res)
        print(f"[{'PASS' if res['ok'] else 'FAIL'}] {res['name']}: admitted={res['admitted']} rejected={res['rejected']} holes={res['holes']} rc={res['rc']} ({res['elapsed_s']}s)", flush=True)
        if not res['ok']:
            print('   tail:', res['output_tail'][-500:].replace('\n', ' | '), flush=True)

    summary = {
        'projects': len(results),
        'passed_projects': sum(1 for r in results if r['ok']),
        'total_admitted': sum(r['admitted'] or 0 for r in results),
        'total_rejected': sum(r['rejected'] or 0 for r in results),
        'total_holes': sum(r['holes'] or 0 for r in results),
        'all_ok': len(results) > 0 and all(r['ok'] for r in results),
        'results': results,
    }
    with open(args.out, 'w') as f:
        json.dump(summary, f, indent=2)
    print(f"=== ANTT MASTER SUMMARY: {summary['passed_projects']}/{summary['projects']} projects OK, admitted={summary['total_admitted']}, rejected={summary['total_rejected']}, holes={summary['total_holes']} ===")
    if summary['all_ok']:
        sys.exit(0)
    sys.exit(0 if args.include_incomplete else 1)


if __name__ == '__main__':
    main()
