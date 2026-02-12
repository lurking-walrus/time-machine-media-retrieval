# Time Machine Media Extractor

Extracts unique photos and videos from all Time Machine APFS snapshots on an external backup drive. Uses SHA-256 content hashing to deduplicate, so you only get one copy of each file even if it appears across dozens of snapshots.

## Prerequisites

- macOS with an APFS-formatted Time Machine backup drive connected
- Python 3 (pre-installed on macOS)
- No third-party dependencies required

## Setup

1. **(Optional)** Create a virtual environment. The script has no third-party dependencies, but this is good practice:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

2. Edit the `.env` file in this folder to match your system:

```bash
# The mounted Time Machine backup volume path
BACKUP_VOLUME=/Volumes/my-volume

# The APFS device identifier for the backup volume
# Find yours with: diskutil info /Volumes/<YourBackupName> | grep "Device Identifier"
BACKUP_DEVICE=/dev/disk3s2

# Path to the user directory inside the backup
# Format: Macintosh HD - Data/Users/<your-username>
USER_SUBPATH=Macintosh HD - Data/Users/my-username

# Where extracted photos/videos will be saved
DEST_DIR=~/Documents/time-machine-media
```

> **Tip:** The `BACKUP_DEVICE` can change if you unplug and replug the drive. Run `diskutil info /Volumes/<YourBackupName> | grep "Device Identifier"` to get the current value.

## Usage

The script requires `sudo` because mounting APFS snapshots needs root privileges.

### Dry run (preview only, no files copied)

```bash
sudo python3 extract_media.py --dry-run
```

This shows how many unique files would be extracted from each snapshot without copying anything. **Always start here.**

### Extract everything

```bash
sudo python3 extract_media.py
```

### Extract photos only (skip videos)

```bash
sudo python3 extract_media.py --photos-only
```

### Save a log file

```bash
sudo python3 extract_media.py --log-file extraction.log
```

### Override the destination folder

```bash
sudo python3 extract_media.py --dest /path/to/another/folder
```

### Scan the entire user home directory

By default, the script only scans common photo locations (Desktop, Documents, Downloads, Movies, Pictures, Google Drive, iCloud, Mail, Messages). To scan everything:

```bash
sudo python3 extract_media.py --scan-all
```

> **Note:** `--scan-all` will pick up images from app caches, IDE folders, and other non-photo sources.

## How It Works

1. Lists all APFS Time Machine snapshots on the backup volume
2. Processes each snapshot from oldest to newest
3. For each snapshot, mounts it read-only to a temp directory
4. Walks the configured user directories looking for photo/video files
5. Computes a SHA-256 hash of each file's contents
6. Copies only files with hashes not yet seen (skips duplicates)
7. Unmounts the snapshot and moves to the next one

This means photos that were deleted between backups will still be recovered from older snapshots, while identical files are never copied twice.

## Re-running the Script

The script is safe to re-run. On startup it indexes any files already in the destination folder and skips them during extraction. This means you can:

- Stop and resume later
- Run again after a new Time Machine backup is created
- Add `--photos-only` first, then run again without it to add videos

## Supported File Types

### Photos

`.jpg` `.jpeg` `.png` `.heic` `.heif` `.tiff` `.tif` `.gif` `.bmp` `.webp` `.raw` `.cr2` `.cr3` `.nef` `.arw` `.dng` `.orf` `.rw2`

### Videos

`.mov` `.mp4` `.m4v` `.avi` `.mkv` `.wmv` `.flv` `.webm`

## Default Scan Directories

When running without `--scan-all`, these directories inside each snapshot are scanned:

- `Desktop`
- `Documents`
- `Downloads`
- `Movies`
- `Pictures` (includes the Apple Photos library)
- `Google Drive`
- `Library/Mail`
- `Library/Messages`
- `Library/CloudStorage`
- `Library/Mobile Documents` (iCloud Drive)

## Troubleshooting

**"Mount failed" warnings for some snapshots**
Some older snapshots may fail to mount if they're corrupted or if the APFS driver has issues. The script logs a warning and moves on to the next snapshot.

**"This script must be run with sudo"**
Mounting APFS snapshots requires root. Run with `sudo python3 extract_media.py`.

**Device identifier changed**
If the drive was unplugged/replugged, update `BACKUP_DEVICE` in `.env`:

```bash
diskutil info /Volumes/my-backup | grep "Device Identifier"
```

**Permission errors reading files**
Some backup files may have restrictive permissions. The script logs these and continues. Running with `sudo` resolves most cases.
