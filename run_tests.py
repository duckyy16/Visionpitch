"""TactiVision 100-Minute El Clásico — Unified Test Runner Script.

Executes automated opaque-box test suites (Tier 1 to Tier 4) and outputs
a structured verification summary report with exit code 0 on pass.

Usage:
    python run_tests.py               # Run all tiers (Tier 1 to Tier 4)
    python run_tests.py --tier 1      # Run Tier 1: Feature Acceptance
    python run_tests.py --tier 2      # Run Tier 2: Boundary Value Analysis
    python run_tests.py --tier 3      # Run Tier 3: Combinatorial & Pairwise
    python run_tests.py --tier 4      # Run Tier 4: Workload & E2E Scenarios
"""

import argparse
import sys
import time
from pathlib import Path

import pytest


TIER_MAP = {
    1: {
        "name": "Tier 1: Feature Acceptance & Unit Sanity",
        "file": "tests/test_tier1_features.py",
        "features": "F1.1–F4.5 Individual Functional Verifications",
    },
    2: {
        "name": "Tier 2: Boundary Value Analysis (BVA) & Stress Limits",
        "file": "tests/test_tier2_boundaries.py",
        "features": "Pitch geometry edges, frame 0/500/150109/150110, window counts, buffer limits, clock 100:00",
    },
    3: {
        "name": "Tier 3: Combinatorial & Pairwise Testing",
        "file": "tests/test_tier3_combinations.py",
        "features": "Substitutions timeline, mixed 22-player frames, RMA anonymity, concurrent WAL read/write",
    },
    4: {
        "name": "Tier 4: Workload & End-to-End Scenarios",
        "file": "tests/test_tier4_scenarios.py",
        "features": "Sub-millisecond query SLA benchmark, 100-min scrubbing lookahead, Joan García analytics",
    },
}


def print_banner():
    banner = """
================================================================================
          TACTIVISION 100-MINUTE EL CLASICO — E2E TEST RUNNER
                 FC Barcelona vs Real Madrid (150,110 frames)
================================================================================
"""
    print(banner)


def run_tier(tier_num: int) -> int:
    meta = TIER_MAP[tier_num]
    print(f"\n>>> Running {meta['name']}...")
    print(f"    Target File: {meta['file']}")
    print(f"    Scope: {meta['features']}")
    print("-" * 80)

    t0 = time.perf_counter()
    exit_code = pytest.main([meta["file"], "-v", "--tb=short"])
    elapsed = time.perf_counter() - t0

    status = "PASSED" if exit_code == 0 else f"FAILED (code {exit_code})"
    print(f"--- {meta['name']}: {status} in {elapsed:.2f}s ---")
    return exit_code


def run_all_tiers() -> int:
    print_banner()
    t_start = time.perf_counter()
    results = {}

    for t_num in sorted(TIER_MAP.keys()):
        code = run_tier(t_num)
        results[t_num] = code
        if code != 0:
            print(f"\n[!] Tier {t_num} failed with code {code}. Halting test execution.")
            break

    total_elapsed = time.perf_counter() - t_start

    print("\n" + "=" * 80)
    print("                       FINAL VERIFICATION SUMMARY")
    print("=" * 80)
    all_passed = True
    for t_num, meta in TIER_MAP.items():
        if t_num in results:
            st = "PASS [OK]" if results[t_num] == 0 else "FAIL [X]"
            if results[t_num] != 0:
                all_passed = False
        else:
            st = "SKIPPED [-]"
            all_passed = False
        print(f"  [{st}]  {meta['name']:<50}")

    print("-" * 80)
    print(f"  Total Duration: {total_elapsed:.2f} seconds")
    print(f"  Overall Status: {'ALL TIERS PASSED - 100% CERTIFIED' if all_passed else 'TEST SUITE FAILED'}")
    print("=" * 80 + "\n")

    return 0 if all_passed else 1


def main():
    parser = argparse.ArgumentParser(description="TactiVision Automated Test Suite Runner")
    parser.add_argument("--tier", type=int, choices=[1, 2, 3, 4], help="Run a specific test tier only (1, 2, 3, or 4)")
    args = parser.parse_args()

    if args.tier:
        print_banner()
        code = run_tier(args.tier)
        sys.exit(code)
    else:
        sys.exit(run_all_tiers())


if __name__ == "__main__":
    main()
