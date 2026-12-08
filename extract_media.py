#!/usr/bin/env python3
"""
Time Machine Photo & Video Extractor

Scans all APFS Time Machine snapshots on the backup drive, finds unique
photos and videos across every snapshot, and copies them to a local folder.
Deduplication is based on SHA-256 file content hashes.

Usage:
    # Preview what would be extracted (no files copied):
    sudo python3 extract_photos.py --dry-run

    # Actually extract the files:
    sudo python3 extract_photos.py

    # Extract photos only (no videos):
    sudo python3 extract_photos.py --photos-only

Note: sudo is required to mount APFS snapshots.
"""

import argparse
import hashlib
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time

# ---------------------------------------------------------------------------
# .env loader (no third-party dependencies)
# ---------------------------------------------------------------------------


def load_dotenv(env_path=None):
    """Read a .env file and set values as environment variable defaults."""
    if env_path is None:
        env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.isfile(env_path):
        return
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            # Only set if not already in the environment (env vars take precedence)
            if key and key not in os.environ:
                os.environ[key] = value


load_dotenv()

# ---------------------------------------------------------------------------
# Configuration (reads from .env / environment, with fallback defaults)
# ---------------------------------------------------------------------------

BACKUP_VOLUME = os.environ.get("BACKUP_VOLUME", "/Volumes/my-backup")
BACKUP_DEVICE = os.environ.get("BACKUP_DEVICE", "/dev/disk3s2")
USER_SUBPATH = os.environ.get("USER_SUBPATH", "Macintosh HD - Data/Users/my-username")
DEFAULT_DEST = os.path.expanduser(
    os.environ.get("DEST_DIR", "~/Documents/time-machine-media")
)

PHOTO_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".heic",
    ".heif",
    ".tiff",
    ".tif",
    ".gif",
    ".bmp",
    ".webp",
    ".raw",
    ".cr2",
    ".cr3",
    ".nef",
    ".arw",
    ".dng",
    ".orf",
    ".rw2",
}
VIDEO_EXTENSIONS = {
    ".mov",
    ".mp4",
    ".m4v",
    ".avi",
    ".mkv",
    ".wmv",
    ".flv",
    ".webm",
}

# Subdirectories of the user home to scan (relative to user home).
# These are the places real photos/videos live.
SCAN_DIRS = [
    "Desktop",
    "Documents",
    "Downloads",
    "Movies",
    "Pictures",  # includes Photos Library
    "Google Drive",
    "Library/Mail",
    "Library/Messages",
    "Library/CloudStorage",
    "Library/Mobile Documents",  # iCloud Drive
]

# Directories to skip while walking inside the scanned dirs
SKIP_DIRS = {
    ".Trash",
    "Caches",
    "cache",
    "node_modules",
    ".git",
    ".npm",
    "DerivedData",
    "__pycache__",
    ".venv",
    "venv",
    "Application Support",
}

HASH_CHUNK_SIZE = 65536  # 64 KB reads for hashing

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def setup_logging(log_file=None):
    handlers = [logging.StreamHandler(sys.stdout)]
    if log_file:
        handlers.append(logging.FileHandler(log_file))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=handlers,
    )


def get_snapshot_names():
    """Return sorted list of APFS snapshot names on the backup volume."""
    result = subprocess.run(
        ["diskutil", "apfs", "listSnapshots", BACKUP_VOLUME],
        capture_output=True,
        text=True,
    )
    names = []
    for line in result.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("Name:"):
            names.append(stripped.split("Name:", 1)[1].strip())
    return sorted(names)


def snapshot_date_label(name):
    """Extract a human-readable date from a snapshot name."""
    # com.apple.TimeMachine.2025-04-15-130114.backup -> 2025-04-15
    parts = name.replace("com.apple.TimeMachine.", "").replace(".backup", "")
    return parts[:10] if len(parts) >= 10 else parts


def mount_snapshot(snapshot_name, mountpoint):
    """Mount an APFS snapshot read-only. Returns True on success."""
    os.makedirs(mountpoint, exist_ok=True)
    result = subprocess.run(
        ["mount_apfs", "-o", "ro", "-s", snapshot_name, BACKUP_DEVICE, mountpoint],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        logging.error("Mount failed for %s: %s", snapshot_name, result.stderr.strip())
        return False
    return True


def unmount_snapshot(mountpoint):
    """Unmount a snapshot, with a force-unmount fallback."""
    result = subprocess.run(["umount", mountpoint], capture_output=True, text=True)
    if result.returncode != 0:
        time.sleep(1)
        subprocess.run(["umount", "-f", mountpoint], capture_output=True, text=True)


def hash_file(filepath):
    """Return the SHA-256 hex digest of a file, or None on error."""
    sha = hashlib.sha256()
    try:
        with open(filepath, "rb") as f:
            while True:
                chunk = f.read(HASH_CHUNK_SIZE)
                if not chunk:
                    break
                sha.update(chunk)
        return sha.hexdigest()
    except (PermissionError, OSError) as exc:
        logging.debug("Cannot read %s: %s", filepath, exc)
        return None


def find_media_files(base_path, extensions):
    """Walk base_path and yield paths to files matching extensions."""
    for root, dirs, files in os.walk(base_path, followlinks=False):
        # Prune directories we don't care about
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if os.path.splitext(name)[1].lower() in extensions:
                yield os.path.join(root, name)


def unique_dest_path(dest_dir, original_name):
    """Return a path in dest_dir that doesn't collide with existing files."""
    base, ext = os.path.splitext(original_name)
    candidate = os.path.join(dest_dir, original_name)
    counter = 1
    while os.path.exists(candidate):
        candidate = os.path.join(dest_dir, f"{base}_{counter}{ext}")
        counter += 1
    return candidate


def find_latest_previous_dir():
    """Find the already-mounted .previous directory on the backup volume."""
    try:
        for item in os.listdir(BACKUP_VOLUME):
            if item.endswith(".previous"):
                candidate = os.path.join(BACKUP_VOLUME, item, USER_SUBPATH)
                if os.path.isdir(candidate):
                    return candidate, item
    except OSError:
        pass
    return None, None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(
        description="Extract unique photos & videos from Time Machine APFS snapshots",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview what would be copied without copying anything",
    )
    parser.add_argument(
        "--dest",
        default=DEFAULT_DEST,
        help=f"Destination folder (default: {DEFAULT_DEST})",
    )
    parser.add_argument(
        "--photos-only",
        action="store_true",
        help="Skip video files, extract photos only",
    )
    parser.add_argument(
        "--scan-all",
        action="store_true",
        help="Scan entire user home (instead of just common photo locations)",
    )
    parser.add_argument(
        "--log-file",
        help="Also write log output to this file",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose logging (log every file processed)",
    )
    args = parser.parse_args()

    setup_logging(args.log_file)
    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    # Check we're running as root (needed for mount_apfs)
    if os.geteuid() != 0:
        logging.error(
            "This script must be run with sudo (required to mount APFS snapshots)."
        )
        sys.exit(1)

    extensions = (
        PHOTO_EXTENSIONS if args.photos_only else (PHOTO_EXTENSIONS | VIDEO_EXTENSIONS)
    )
    dest_dir = args.dest

    logging.info("=" * 60)
    logging.info("Time Machine Photo & Video Extractor")
    logging.info("=" * 60)
    if args.dry_run:
        logging.info("*** DRY RUN — no files will be copied ***")
    logging.info("Destination : %s", dest_dir)
    logging.info(
        "File types  : %s", "photos only" if args.photos_only else "photos + videos"
    )
    logging.info(
        "Scan scope  : %s",
        "entire user home" if args.scan_all else "common photo/video locations",
    )

    if not args.dry_run:
        os.makedirs(dest_dir, exist_ok=True)

    # --- Dedup: index files already in destination ---
    seen_hashes = set()
    if os.path.isdir(dest_dir):
        logging.info("Indexing existing files in destination for dedup...")
        existing_count = 0
        for fpath in find_media_files(dest_dir, extensions):
            h = hash_file(fpath)
            if h:
                seen_hashes.add(h)
                existing_count += 1
        logging.info(
            "Indexed %d existing files (%d unique hashes)",
            existing_count,
            len(seen_hashes),
        )

    # --- Discover snapshots ---
    snapshots = get_snapshot_names()
    logging.info("Found %d Time Machine snapshots", len(snapshots))

    # Find the already-mounted "previous" directory for the latest snapshot
    prev_user_path, prev_dir_name = find_latest_previous_dir()
    # Determine which snapshot name corresponds to the .previous dir
    prev_snapshot_name = None
    if prev_dir_name:
        # "2026-02-12-093429.previous" -> match to snapshot ending in that timestamp
        ts = prev_dir_name.replace(".previous", "")
        for sn in snapshots:
            if ts in sn:
                prev_snapshot_name = sn
                break

    # --- Process each snapshot (oldest first) ---
    stats = {"found": 0, "copied": 0, "dup": 0, "err": 0}

    for idx, snap_name in enumerate(snapshots, 1):
        date_label = snapshot_date_label(snap_name)
        logging.info("")
        logging.info("--- [%d/%d] %s ---", idx, len(snapshots), date_label)

        # Decide how to access this snapshot's files
        mounted = False
        mountpoint = None

        if snap_name == prev_snapshot_name and prev_user_path:
            # Use the already-mounted .previous directory
            user_path = prev_user_path
            logging.info("Using already-mounted .previous directory")
        else:
            # Mount the snapshot to a temp dir
            mountpoint = tempfile.mkdtemp(prefix="tm_photo_")
            logging.info("Mounting snapshot...")
            mounted = mount_snapshot(snap_name, mountpoint)
            if not mounted:
                logging.warning("Skipping (could not mount)")
                try:
                    os.rmdir(mountpoint)
                except OSError:
                    pass
                continue
            user_path = os.path.join(mountpoint, USER_SUBPATH)

        if not os.path.isdir(user_path):
            logging.warning("User directory not found, skipping")
            if mounted and mountpoint:
                unmount_snapshot(mountpoint)
                try:
                    os.rmdir(mountpoint)
                except OSError:
                    pass
            continue

        # Build list of directories to scan
        if args.scan_all:
            scan_roots = [user_path]
        else:
            scan_roots = []
            for subdir in SCAN_DIRS:
                candidate = os.path.join(user_path, subdir)
                if os.path.isdir(candidate):
                    scan_roots.append(candidate)

        # Find and process media files
        logging.info("Scanning %d directories...", len(scan_roots))
        snap_found = 0
        snap_new = 0
        snap_dup = 0

        for scan_root in scan_roots:
            for fpath in find_media_files(scan_root, extensions):
                snap_found += 1
                if snap_found % 200 == 0:
                    logging.info(
                        "  ... scanned %d files so far (%d new)", snap_found, snap_new
                    )

                logging.debug("Processing: %s", fpath)
                file_hash = hash_file(fpath)
                if file_hash is None:
                    stats["err"] += 1
                    continue

                if file_hash in seen_hashes:
                    snap_dup += 1
                    logging.debug("  -> Duplicate (skipped)")
                    continue

                seen_hashes.add(file_hash)
                snap_new += 1
                original_name = os.path.basename(fpath)
                logging.debug("  -> NEW file found: %s", original_name)

                if not args.dry_run:
                    dest_path = unique_dest_path(dest_dir, original_name)
                    try:
                        shutil.copy2(fpath, dest_path)
                    except (PermissionError, OSError) as exc:
                        logging.warning("Copy failed for %s: %s", fpath, exc)
                        stats["err"] += 1
                        snap_new -= 1
                        continue

        stats["found"] += snap_found
        stats["copied"] += snap_new
        stats["dup"] += snap_dup

        logging.info(
            "Snapshot done: %d found, %d new, %d duplicates",
            snap_found,
            snap_new,
            snap_dup,
        )

        # Cleanup
        if mounted and mountpoint:
            unmount_snapshot(mountpoint)
            try:
                os.rmdir(mountpoint)
            except OSError:
                pass

    # --- Summary ---
    logging.info("")
    logging.info("=" * 60)
    logging.info("SUMMARY")
    logging.info("=" * 60)
    logging.info("Snapshots processed       : %d", len(snapshots))
    logging.info("Total media files scanned : %d", stats["found"])
    verb = "would be copied" if args.dry_run else "copied"
    logging.info("Unique files %-14s: %d", verb, stats["copied"])
    logging.info("Duplicates skipped        : %d", stats["dup"])
    logging.info("Errors / unreadable       : %d", stats["err"])
    logging.info("Destination               : %s", dest_dir)
    if args.dry_run:
        logging.info("")
        logging.info("This was a DRY RUN. Re-run without --dry-run to copy files.")


if __name__ == "__main__":
    main()
