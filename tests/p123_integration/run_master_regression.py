#!/usr/bin/env python3
"""Master sequential P0–P3 regression sweep for remotion-rattle.

Runs every P0, P1, P2, P3 test suite and formal-proof suite sequentially on an idle machine,
capturing per-suite pass/exit/duration into /tmp/p123_master_regression_report.json.

Exit code 0 iff every suite passes with 0 AnTT holes / rejections and all determinism checks match.
Uses process groups with SIGTERM/SIGKILL on timeout so no test process is ever orphaned.
"""
import hashlib
import json
import os
import signal
import subprocess
import sys
import time

REPO = '/home/antigravity/remotion-rattle'
OUT_JSON = '/tmp/p123_master_regression_report.json'
LOG_DIR = '/tmp/p123_master_logs'
os.makedirs(LOG_DIR, exist_ok=True)


def run_cmd(name: str, cmd: list[str] | str, cwd: str = REPO, timeout_s: int = 600, env: dict | None = None, shell: bool = False) -> dict:
    t0 = time.time()
    log_path = os.path.join(LOG_DIR, f'{len(results):03d}_{name}.log'.replace('/', '_'))
    e = dict(os.environ)
    e['PYTHONPATH'] = '/tmp/p1_jsonschema_lib' + (':' + e['PYTHONPATH'] if e.get('PYTHONPATH') else '')
    if env:
        e.update(env)
    with open(log_path, 'wb') as lf:
        if shell:
            p = subprocess.Popen(['bash', '-c', cmd], cwd=cwd, stdin=subprocess.DEVNULL,
                                 stdout=lf, stderr=subprocess.STDOUT, env=e, start_new_session=True)
        else:
            p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL,
                                 stdout=lf, stderr=subprocess.STDOUT, env=e, start_new_session=True)
        timed_out = False
        try:
            rc = p.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.wait()
            rc = -999
    dt = round(time.time() - t0, 2)
    tail = ''
    try:
        with open(log_path, 'r', errors='replace') as f:
            tail = f.read()[-800:]
    except Exception:
        pass
    ok = (not timed_out and rc == 0)
    rec = {'name': name, 'ok': ok, 'rc': rc, 'timed_out': timed_out, 'wall_s': dt, 'log': log_path, 'tail': tail}
    results.append(rec)
    print(f"[{'PASS' if ok else 'FAIL'}] {name} (rc={rc}, {dt}s)" + ('' if ok else f' -> {log_path}'), flush=True)
    if not ok:
        print('   tail: ' + tail[-400:].replace('\n', ' | '), flush=True)
    return rec


results = []
PY = sys.executable or 'python3'


def check_pure_elf_determinism():
    # Only harnesses whose main() is self-contained with no argv[1] mode selector belong here.
    # imgcodec, img2, fonts_layout and 3d_v2 expect argv[1] = mode and binary fixture on stdin
    # (bare invocation intentionally exits rc=2 usage); those are covered by their drivers below.
    bins = [
        ('math4', 'build/p1/math4_harness'),
        ('paths2', 'build/p1/paths2_harness'),
        ('rgba2', 'build/p1/rgba2_harness'),
        ('dsp4', 'build/p1/dsp4_harness'),
        ('unified_p1', 'build/p1/unified_p1_harness'),
    ]
    for label, rel in bins:
        p = os.path.join(REPO, rel)
        if not os.path.isfile(p):
            results.append({'name': f'pure_elf_determinism_{label}', 'ok': False, 'error': 'binary missing', 'wall_s': 0})
            print(f'[FAIL] pure_elf_determinism_{label}: missing {p}', flush=True)
            continue
        try:
            t0 = time.time()
            outs = []
            for _ in range(2):
                r = subprocess.run(['bash', '-c', f'ulimit -s 8192; exec {p}'], stdin=subprocess.DEVNULL,
                                   capture_output=True, timeout=90)
                if r.returncode != 0:
                    raise RuntimeError(f'rc={r.returncode} stderr={r.stderr[:150]!r}')
                outs.append(r.stdout)
            h = hashlib.sha256(outs[0]).hexdigest()
            ok = (outs[0] == outs[1] and len(outs[0]) > 0)
            rec = {'name': f'pure_elf_determinism_{label}', 'ok': ok, 'bytes': len(outs[0]), 'sha256': h,
                   'wall_s': round(time.time() - t0, 2)}
            results.append(rec)
            print(f"[{'PASS' if ok else 'FAIL'}] pure_elf_determinism_{label}: {len(outs[0])} B sha={h[:16]}", flush=True)
        except Exception as e:
            results.append({'name': f'pure_elf_determinism_{label}', 'ok': False, 'error': str(e), 'wall_s': 0})
            print(f'[FAIL] pure_elf_determinism_{label}: {e}', flush=True)


def main():
    t_all = time.time()
    print('=== START MASTER SEQUENTIAL P0-P3 REGRESSION SWEEP ===', flush=True)

    # Proofs & P0
    run_cmd('p0_check_proofs_script', './scripts/check-proofs.sh', timeout_s=300, shell=True)
    run_cmd('all_antt_no_cache_9_projects', [PY, 'tests/p123_integration/check_all_anTT_proofs.py', '--out', '/tmp/p123_master_sweep_proofs.json'], timeout_s=600)
    # Also assert master proofs summary fields explicitly
    try:
        pj = json.load(open('/tmp/p123_master_sweep_proofs.json'))
        p_ok = pj.get('all_ok') and pj.get('total_holes') == 0 and pj.get('total_rejected') == 0 and pj.get('total_admitted', 0) >= 502
        results.append({'name': 'anttt_master_assert_502_0_0', 'ok': p_ok, 'admitted': pj.get('total_admitted'), 'rejected': pj.get('total_rejected'), 'holes': pj.get('total_holes'), 'wall_s': 0})
        print(f"[{'PASS' if p_ok else 'FAIL'}] anttt_master_assert_502_0_0: {pj.get('total_admitted')}/{pj.get('total_rejected')}/{pj.get('total_holes')}", flush=True)
    except Exception as e:
        results.append({'name': 'anttt_master_assert_502_0_0', 'ok': False, 'error': str(e), 'wall_s': 0})

    run_cmd('p0_self_test_ulimit8192', 'ulimit -s 8192; exec ./build/remotion-rattle --self-test', shell=True, timeout_s=120)
    run_cmd('p0_studio_tests', [PY, 'tests/p0/studio/test_studio_p0.py'], timeout_s=180)
    run_cmd('p0_scripts_tools_e2e_quick', [PY, 'tests/p0/acceptance/test_e2e_cross.py'], timeout_s=600) if os.path.exists(os.path.join(REPO, 'tests/p0/acceptance/test_e2e_cross.py')) else None

    # Pure-Rattle ELF determinism under default stack
    check_pure_elf_determinism()

    # Full pure-Rattle crate test drivers (each invokes existing build/p1/*_harness with
    # mode argv[1] + stdin fixtures under ulimit -s 8192 and asserts repeat SHA determinism)
    run_cmd('driver_math4', [PY, 'scripts/p1/run_math4_tests.py'], timeout_s=600)
    run_cmd('driver_paths2', [PY, 'scripts/p1/run_paths2_tests.py'], timeout_s=600)
    run_cmd('driver_rgba2', [PY, 'scripts/p1/run_rgba2_tests.py'], timeout_s=600)
    run_cmd('driver_dsp4', [PY, 'scripts/p1/run_dsp4_tests.py'], timeout_s=600)
    run_cmd('driver_imgcodec', [PY, 'scripts/p1/run_imgcodec_tests.py'], timeout_s=600)
    run_cmd('driver_img2', [PY, 'scripts/p1/run_img2_tests.py'], timeout_s=900)
    run_cmd('driver_fonts_layout', [PY, 'scripts/p1/run_fonts_layout_tests.py'], timeout_s=600)
    run_cmd('driver_3d_v2', [PY, 'scripts/p1/run_3d_v2_tests.py'], timeout_s=900)

    # Pure math/Python unit suites we authored
    run_cmd('scene_ir_tests', [PY, 'tools/scene_ir/test_scene_ir.py'], timeout_s=180)
    run_cmd('registry_tests', [PY, 'tools/scene_ir/test_registry.py'], env={'PYTHONPATH': '/tmp/p1_jsonschema_lib'}, timeout_s=120)
    run_cmd('render_barrier_tests', [PY, 'tools/render_barrier/test_render_barrier.py'], timeout_s=120)
    run_cmd('transitions_extra_tests', [PY, 'tools/transitions_extra/test_transitions_extra.py'], timeout_s=180)
    run_cmd('light_leaks_tests', [PY, 'tools/light_leaks/test_light_leaks.py'], timeout_s=180)

    # Media, codecs, DSP & font bridges
    run_cmd('fonts_ssim_tests', [PY, 'tools/fonts_ffi/test_fonts_ssim.py'], timeout_s=300)
    run_cmd('codec_ffi_libav_tests', [PY, 'tools/codec_ffi/test_codec_ffi.py'], timeout_s=300)
    run_cmd('media_ffi_pipe_tests', [PY, 'tools/media_ffi/test_media_p1.py'], timeout_s=300)
    run_cmd('audio_drift_600s_check', [PY, 'tools/media_ffi/audio_drift_check.py'], timeout_s=300)
    run_cmd('stream_mix_4track_600s_tests', [PY, 'tools/stream_mix/test_stream_mix.py'], timeout_s=600)
    run_cmd('codec_matrix_full_tests', [PY, 'tools/codec_matrix/test_codec_matrix.py'], timeout_s=600)

    # P2 TSX, SDK, Player, Studio
    run_cmd('tsx_compiler_original_56', [PY, 'tools/tsx_compiler/test_p2_tsx.py'], timeout_s=600)
    run_cmd('tsx_compiler_extra_106', [PY, 'tools/tsx_compiler/test_p2_extra.py'], timeout_s=600)
    run_cmd('tsx_via_renderer_35_gate', ['node', 'tests/p123_integration/tsx_renderer_gate.mjs'], timeout_s=600)
    run_cmd('sdk_cli_mcp_all_suites', ['bash', 'packages/cli/tests/run_all.sh'], timeout_s=900)
    run_cmd('player_wasm_react_webcodecs', ['node', 'test_player_p2.mjs'], cwd=os.path.join(REPO, 'packages/player'), timeout_s=300)
    run_cmd('studio_v5_tests', [PY, 'tests/studio_v5/test_studio_v5.py'], timeout_s=300)

    # P3 graphics ecosystem
    run_cmd('skia_sksl_wgpu_150', [PY, 'tools/skia_gpu/test_skia_gpu.py'], timeout_s=600)
    run_cmd('lottie_full_tests', [PY, 'tools/lottie/test_lottie_p3.py'], timeout_s=300)
    run_cmd('rive_full_tests', [PY, 'tools/rive/test_rive_p3.py'], timeout_s=300)
    run_cmd('p3_master_4k_composite', [PY, 'tests/p123_integration/p3_master_composite.py'], timeout_s=600)

    # P3 security & observability & cloud
    run_cmd('sandbox_escape_rlimits', [PY, 'tools/sandbox/test_sandbox.py'], timeout_s=300)
    run_cmd('network_egress_block_tests', [PY, 'tools/sandbox/test_network_egress.py'], timeout_s=300)
    run_cmd('fuzz_escape_180_cases', [PY, 'tools/sandbox/fuzz_escape_suite.py'], timeout_s=300)
    run_cmd('otel_telemetry_tests', [PY, 'tools/telemetry/test_telemetry.py'], timeout_s=300)
    run_cmd('metrics_and_presign_tests', [PY, 'tools/telemetry/test_metrics_presign.py'], timeout_s=300)
    run_cmd('cloud_lambda_cloudrun_9_suites', ['node', 'cloud/tests/run_cloud_tests.mjs'], timeout_s=600)

    passed = sum(1 for r in results if r.get('ok'))
    total = len(results)
    wall = round(time.time() - t_all, 1)
    summary = {'total_checks': total, 'passed': passed, 'all_ok': passed == total, 'wall_s': wall, 'results': results}
    with open(OUT_JSON, 'w') as f:
        json.dump(summary, f, indent=2)
    print(f'=== MASTER SEQUENTIAL SWEEP COMPLETE: {passed}/{total} checks passed in {wall}s -> {OUT_JSON} ===', flush=True)
    sys.exit(0 if summary['all_ok'] else 1)


if __name__ == '__main__':
    main()
