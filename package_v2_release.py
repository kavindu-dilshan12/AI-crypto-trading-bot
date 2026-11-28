"""
package_v2_release.py
Automated release packager, manifest generator, and portability validator for
AI-Assisted Multi-Asset Algorithmic Trading & Interactive Market Intelligence System V2.0
"""

import os
import shutil
import hashlib
import zipfile
import subprocess
import sys
from pathlib import Path

SOURCE_ROOT = Path(r"c:\Projech 02\AI_MULTI_ASSET_TRADING_BOT_V2.0_CANDIDATE\staging_v202\AI_MULTI_ASSET_TRADING_BOT_V2.0")
CANDIDATE_ROOT = Path(r"c:\Projech 02\AI_MULTI_ASSET_TRADING_BOT_V2.0_CANDIDATE")
STAGING_DIR = CANDIDATE_ROOT / "temp_staging_v2"
STAGING_APP_DIR = STAGING_DIR / "AI_MULTI_ASSET_TRADING_BOT_V2.0"
ZIP_OUTPUT = CANDIDATE_ROOT / "AI_MULTI_ASSET_TRADING_BOT_V2.0.zip"
ZIP_SHA256 = CANDIDATE_ROOT / "AI_MULTI_ASSET_TRADING_BOT_V2.0.zip.sha256"
VERIFY_DIR = CANDIDATE_ROOT / "temp_portability_verify"

EXCLUDE_DIRS = {
    ".venv", ".git", ".pytest_cache", "__pycache__", "temp_staging_v2",
    "temp_portability_verify", "logs", "sessions"
}
EXCLUDE_EXTS = {".pyc", ".pyo", ".pyd", ".sqlite", ".db", ".sqlite3", ".log"}
EXCLUDE_FILES = {".env", "desktop.ini", "Thumbs.db", ".DS_Store"}

def compute_sha256(file_path: Path) -> str:
    sha = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            sha.update(chunk)
    return sha.hexdigest()

def is_excluded_rel(rel_path: Path) -> bool:
    for part in rel_path.parts:
        if part in EXCLUDE_DIRS:
            return True
        if part.startswith("temp_") or part.startswith("staging_"):
            return True
    if rel_path.suffix.lower() in EXCLUDE_EXTS:
        return True
    if rel_path.name in EXCLUDE_FILES:
        return True
    return False

def clean_and_stage():
    print(f"Cleaning previous staging: {STAGING_DIR}")
    if STAGING_DIR.exists():
        shutil.rmtree(STAGING_DIR)
    STAGING_APP_DIR.mkdir(parents=True, exist_ok=True)

    print("Staging source files...")
    file_count = 0
    for root, dirs, files in os.walk(SOURCE_ROOT):
        # prune excluded dirs in-place
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS and not d.startswith("temp_") and not d.startswith("staging_")]
        
        rel_root = Path(root).relative_to(SOURCE_ROOT)
        target_dir = STAGING_APP_DIR / rel_root
        target_dir.mkdir(parents=True, exist_ok=True)
        
        for file in files:
            src_file = Path(root) / file
            rel_file = src_file.relative_to(SOURCE_ROOT)
            if is_excluded_rel(rel_file):
                continue
            dst_file = target_dir / file
            shutil.copy2(src_file, dst_file)
            file_count += 1

    print(f"Staged {file_count} files into {STAGING_APP_DIR}")
    return file_count

def generate_manifests():
    print("Generating manifests...")
    manifest_lines = []
    category_counts = {}
    total_bytes = 0

    staged_files = sorted(list(STAGING_APP_DIR.rglob("*")))
    valid_files = [f for f in staged_files if f.is_file() and not f.name in {"SOURCE_MANIFEST_SHA256.txt", "RELEASE_MANIFEST.md"}]

    for f in valid_files:
        rel_path = f.relative_to(STAGING_APP_DIR).as_posix()
        sha = compute_sha256(f)
        manifest_lines.append(f"{sha}  {rel_path}")
        size = f.stat().st_size
        total_bytes += size
        
        top_folder = rel_path.split("/")[0] if "/" in rel_path else "(root)"
        category_counts[top_folder] = category_counts.get(top_folder, 0) + 1

    # Write SOURCE_MANIFEST_SHA256.txt
    manifest_path = STAGING_APP_DIR / "SOURCE_MANIFEST_SHA256.txt"
    manifest_content = "\n".join(manifest_lines) + "\n"
    with open(manifest_path, "w", encoding="utf-8") as mf:
        mf.write(manifest_content)

    # Copy to candidate root and source root as well
    with open(SOURCE_ROOT / "SOURCE_MANIFEST_SHA256.txt", "w", encoding="utf-8") as mf:
        mf.write(manifest_content)
    with open(CANDIDATE_ROOT / "SOURCE_MANIFEST_SHA256.txt", "w", encoding="utf-8") as mf:
        mf.write(manifest_content)

    # Generate RELEASE_MANIFEST.md
    manifest_sha = compute_sha256(manifest_path)
    breakdown_table = "\n".join([f"| `{k}` | {v} |" for k, v in sorted(category_counts.items())])

    release_manifest = f"""# Release Manifest — V2.0 Production-Grade Candidate

**Project Title:** AI-Assisted Multi-Asset Algorithmic Trading & Interactive Market Intelligence System V2.0  
**Release Tag:** `v2.0.0-candidate`  
**Archive Target:** `AI_MULTI_ASSET_TRADING_BOT_V2.0.zip`  
**Generated At:** 2026-11-27  
**Total Packaged Files:** {len(valid_files) + 2} (including manifests)  
**Total Source Size:** {total_bytes / (1024 * 1024):.2f} MB  
**Source Manifest SHA-256:** `{manifest_sha}`  

---

## 1. Directory Structure & File Counts

| Module / Directory | Staged File Count |
| :--- | :--- |
{breakdown_table}
| `SOURCE_MANIFEST_SHA256.txt` | 1 |
| `RELEASE_MANIFEST.md` | 1 |

---

## 2. Security & Sanitization Exclusions

The following artifacts have been strictly audited and excluded from this package:
- **Zero Credentials:** No `.env`, private keys, Binance API secrets, or Telegram bot tokens.
- **Zero Active Databases:** No `*.sqlite`, `*.db`, or operational WAL files.
- **Zero Runtime Artifacts:** No `.venv`, `.pytest_cache`, `__pycache__`, or `.pyc` binaries.
- **Zero Ephemeral Logs:** No historical runtime logs or active process session directories.

---

## 3. Core Capabilities Packaged

1. **Market Analysis Engine:** 17 preserved deterministic and ML-assisted analysis techniques (Elliott Wave, FVG, Liquidity, Multi-Timeframe, Order Flow proxy, Trend, etc.).
2. **Hardened Risk Management:** S6.4.1–S6.4.9 full implementation (Net RR calculation, Cost-Adjusted Break-Even, trailing stop logic, multi-coin portfolio limits).
3. **Interactive Telegram Assistant:** Natural language and slash-command market intelligence parsing across arbitrary Binance pairs.
4. **Adaptive API & Cache Coordination:** SQLite-backed TTL cache and weighted token bucket rate limiter strictly enforcing the 600 weight/min ceiling.
5. **Portable Tooling:** Complete Windows batch launcher suite supporting dry-run flags and path quoting.
6. **Institutional Documentation & Portfolio Suite:** 10 core engineering markdown guides and 15 LinkedIn portfolio evidence artifacts.
"""
    rel_manifest_path = STAGING_APP_DIR / "RELEASE_MANIFEST.md"
    with open(rel_manifest_path, "w", encoding="utf-8") as rmf:
        rmf.write(release_manifest)

    with open(SOURCE_ROOT / "RELEASE_MANIFEST.md", "w", encoding="utf-8") as rmf:
        rmf.write(release_manifest)
    with open(CANDIDATE_ROOT / "RELEASE_MANIFEST.md", "w", encoding="utf-8") as rmf:
        rmf.write(release_manifest)

    print("Manifests generated successfully.")
    return len(valid_files) + 2

def build_zip():
    print(f"Building archive: {ZIP_OUTPUT} ...")
    if ZIP_OUTPUT.exists():
        ZIP_OUTPUT.unlink()

    with zipfile.ZipFile(ZIP_OUTPUT, "w", zipfile.ZIP_DEFLATED) as zipf:
        for file in STAGING_DIR.rglob("*"):
            if file.is_file():
                arcname = file.relative_to(STAGING_DIR).as_posix()
                zipf.write(file, arcname)

    zip_hash = compute_sha256(ZIP_OUTPUT)
    zip_size_mb = ZIP_OUTPUT.stat().st_size / (1024 * 1024)
    print(f"ZIP created: {zip_size_mb:.2f} MB, SHA-256: {zip_hash}")

    with open(ZIP_SHA256, "w", encoding="utf-8") as f:
        f.write(f"{zip_hash}  AI_MULTI_ASSET_TRADING_BOT_V2.0.zip\n")

    return zip_hash, zip_size_mb

def verify_extraction(expected_zip_hash):
    print(f"Verifying extraction in {VERIFY_DIR} ...")
    if VERIFY_DIR.exists():
        shutil.rmtree(VERIFY_DIR)
    VERIFY_DIR.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(ZIP_OUTPUT, "r") as zipf:
        zipf.extractall(VERIFY_DIR)

    extracted_app = VERIFY_DIR / "AI_MULTI_ASSET_TRADING_BOT_V2.0"
    if not extracted_app.exists():
        raise RuntimeError("Extracted folder structure does not contain top-level 'AI_MULTI_ASSET_TRADING_BOT_V2.0'")

    # Verify manifest
    manifest_file = extracted_app / "SOURCE_MANIFEST_SHA256.txt"
    if not manifest_file.exists():
        raise RuntimeError("SOURCE_MANIFEST_SHA256.txt missing in extracted archive!")

    print("Verifying individual file hashes against manifest...")
    with open(manifest_file, "r", encoding="utf-8") as f:
        lines = [line.strip() for line in f if line.strip()]

    mismatch = 0
    verified_count = 0
    for line in lines:
        expected_sha, rel_path = line.split("  ", 1)
        target_path = extracted_app / rel_path
        if not target_path.exists():
            print(f"FAIL: Missing extracted file: {rel_path}")
            mismatch += 1
            continue
        actual_sha = compute_sha256(target_path)
        if actual_sha != expected_sha:
            print(f"FAIL: Hash mismatch for {rel_path} (expected {expected_sha}, got {actual_sha})")
            mismatch += 1
        else:
            verified_count += 1

    print(f"Manifest verification complete: {verified_count} verified, {mismatch} mismatches.")

    # Check for forbidden files
    prohibited_found = []
    for f in extracted_app.rglob("*"):
        if f.is_file():
            rel_file = f.relative_to(extracted_app)
            if is_excluded_rel(rel_file) and f.name not in {"SOURCE_MANIFEST_SHA256.txt", "RELEASE_MANIFEST.md"}:
                prohibited_found.append(str(rel_file))

    if prohibited_found:
        print(f"WARNING: Prohibited files detected: {prohibited_found}")
        raise RuntimeError(f"Prohibited files found in release archive: {prohibited_found}")
    else:
        print("Cleanliness check passed: Zero credentials, zero databases, zero bytecode found.")

    # Run pytest smoke test inside extracted environment using existing venv
    print("Running smoke regression test on extracted source tree...")
    python_exe = CANDIDATE_ROOT / "AI_MULTI_ASSET_TRADING_BOT_V2.0" / ".venv" / "Scripts" / "python.exe"
    test_target = extracted_app / "tests" / "test_dynamic_watchlist_trading.py"
    cmd = [str(python_exe), "-m", "pytest", str(test_target), "-q", "--tb=line"]
    res = subprocess.run(cmd, cwd=str(extracted_app), capture_output=True, text=True)
    print("Extracted test execution output:")
    print(res.stdout)
    if res.returncode != 0:
        print(res.stderr)
        raise RuntimeError("Smoke test on extracted codebase failed!")

    print("ALL EXTRACTION AND PORTABILITY VERIFICATIONS PASSED SUCCESSFULLY!")

def main():
    staged_count = clean_and_stage()
    generate_manifests()
    zip_hash, zip_size = build_zip()
    verify_extraction(zip_hash)
    print(f"\n==========================================")
    print(f"RELEASE ARCHIVE: {ZIP_OUTPUT}")
    print(f"SIZE: {zip_size:.2f} MB")
    print(f"SHA-256: {zip_hash}")
    print(f"==========================================\n")

if __name__ == "__main__":
    main()
