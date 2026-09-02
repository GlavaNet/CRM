# Backups

`scripts/backup.sh` takes a weekly encrypted snapshot of your SQLite database
following the 3-2-1 rule: 3 copies, 2 media types, 1 offsite. All copies are
encrypted with [age](https://github.com/FiloSottile/age) before they leave
the machine, so nothing readable ever touches a third-party service.

- Copy 1: the live database (auto-detected in `DATA_DIR` - see below)
- Copy 2: local backup dir + optionally a second disk/mount
- Copy 3: offsite - a remote device you own (via Tailscale), and/or an encrypted
  cloud destination (via rclone, e.g. Backblaze B2 free tier)

Nothing here is tied to a specific project name - set `PROJECT_NAME` in
`.env` and it's used consistently for backup filenames, the cron entry tag,
and the systemd unit name.

### Which database file gets backed up

`backup.sh` doesn't assume a fixed filename. It looks for a single `.db` file
directly inside `DATA_DIR` and backs that up:

- **Exactly one `.db` file found** - used automatically, no config needed.
- **Zero `.db` files found** - the script exits with an error rather than
  silently backing up nothing.
- **More than one `.db` file found** - the script exits with an error and
  lists every match, since it can't guess which one is the live database.
  Set `BACKUP_DB_PATH` in `.env` to the correct file to resolve this:
  ```
  BACKUP_DB_PATH=/path/to/data/the_real_one.db
  ```
  Setting `BACKUP_DB_PATH` skips auto-detection entirely, so it also works
  if you'd rather always point at an explicit path.

`check-deps.sh` uses the same detection logic, so running it will surface
zero-match/multi-match problems before you ever run a real backup.

## One-time setup

1. Generate a keypair:
   ```
   age-keygen -o ~/.age/backup-key.txt
   chmod 600 ~/.age/backup-key.txt
   ```
2. Store `~/.age/backup-key.txt` somewhere **other than** your backup destinations
   (password manager, printed copy, etc). Losing it makes all backups unreadable -
   there is no recovery.
3. Add your config to `.env` (see the header comment in `scripts/backup.sh`
   for the full list of variables). At minimum:
   ```
   PROJECT_NAME=myapp                  # optional but recommended - see below
   DATA_DIR=/path/to/data
   BACKUP_LOCAL_DIR=/path/to/backups
   BACKUP_AGE_RECIPIENT=<public key from step 1>
   ```
   `PROJECT_NAME` defaults to `backup` if left unset, which works fine but
   makes backup filenames and unit names less identifiable if you're ever
   running more than one of these on the same machine.
4. If using Tailscale offsite: join both machines to your tailnet, set up SSH key
   auth, and create the remote directory.
5. If using rclone/cloud offsite: run `rclone config` to add your remote.
6. Verify everything is in place:
   ```
   ./scripts/check-deps.sh
   ```

## Running

Manually:
```
./scripts/backup.sh
```

### Automated (optional): cron or systemd

Two installer scripts set up a recurring weekly run for you. Both are
idempotent (safe to re-run) and reversible (`--uninstall`). Pick one -
don't run both, or backups will fire twice.

**`scripts/setup.sh` checks for you.** After installing dependencies and
setting up `.venv`, it looks for an existing cron entry or systemd timer
(matching your `PROJECT_NAME`). If neither is found and you're running
interactively, it prompts:
```
How would you like weekly backups scheduled?
  1) cron     - simpler, no root required
  2) systemd  - requires root, gives journalctl logging + auto catch-up
  3) skip     - don't set one up now
```
and runs the matching installer for you. If one is already installed, it
just reports that and moves on - it will never install a second scheduler
on top of an existing one. Running non-interactively (`--yes`, or no tty,
e.g. in CI) skips the prompt entirely and tells you to run the installer
manually, rather than guessing which you'd want. If both a cron entry and a
systemd timer are ever present at once, `setup.sh` warns that backups will
run twice.

You can also run either installer directly instead of going through `setup.sh`:

**cron** - simpler, no root required, works on any Unix-like system:
```
./scripts/install-backup-cron.sh                          # weekly, Sun 02:00
./scripts/install-backup-cron.sh --schedule "0 3 * * 0"   # custom schedule
./scripts/install-backup-cron.sh --uninstall
```
Logs go to `backup.log` next to `scripts/`. Verify with `crontab -l`.
`backup.sh` rotates this log itself on every run - no logrotate, no root,
no separate script. Once `backup.log` passes `BACKUP_LOG_MAX_BYTES` (default
5 MB), the script gzips the old content alongside it with a timestamp and
starts the log fresh, keeping the last `BACKUP_LOG_KEEP` rotations (default
8). Both are optional `.env` overrides:
```
BACKUP_LOG_MAX_BYTES=5242880
BACKUP_LOG_KEEP=8
```
Not needed for the systemd path below - journald handles that automatically.

**systemd** - requires root, gives you `journalctl` logging, automatic
catch-up if the machine was off at the scheduled time, and light sandboxing:
```
sudo ./scripts/install-backup-systemd.sh                                  # weekly, Sun 02:00
sudo ./scripts/install-backup-systemd.sh --schedule "Sun *-*-* 03:00:00"  # custom OnCalendar
sudo ./scripts/install-backup-systemd.sh --user chris                     # run as a specific user
sudo ./scripts/install-backup-systemd.sh --name myapp                     # override the unit name
sudo ./scripts/install-backup-systemd.sh --uninstall
```
The unit is named `<PROJECT_NAME>-backup` by default (from `.env`), or use
`--name` to set it explicitly. Check status with:
```
systemctl status <name>-backup.timer          # confirm it's active and see next run
systemctl list-timers <name>-backup.timer      # see next scheduled run time
journalctl -u <name>-backup.service            # view backup logs
```

If `BACKUP_LOCAL_DIR`, `BACKUP_SECOND_DISK_DIR`, or `DATA_DIR` live
outside the run-as user's home directory, the installer will print a note
about adding `ReadWritePaths=` to the generated service file - systemd's
sandboxing otherwise makes most of the filesystem read-only to the unit.

## Restoring

```
./scripts/restore.sh /path/to/backup_YYYYMMDD.db.gz.age [output_path]   # explicit file
./scripts/restore.sh --local [output_path]                              # latest from BACKUP_LOCAL_DIR
./scripts/restore.sh --disk2 [output_path]                              # latest from BACKUP_SECOND_DISK_DIR
./scripts/restore.sh --tailscale [output_path]                          # latest from the Tailscale remote
./scripts/restore.sh --rclone [output_path]                             # latest from the rclone/cloud remote
```

The four flags read the matching `.env` variables and automatically pick
the most recent `.db.gz.age` by timestamp - no need to go find the filename
yourself. `--disk2`, `--tailscale`, and `--rclone` print `value not set` and
exit if that source isn't configured, since they're optional. `[output_path]`
can be a specific file, or a directory (existing, or ending in `/`) to
restore into - the filename is derived automatically in that case.

### Integrity verification

Every restore runs through up to three independent checks, depending on
which flag you used:

1. **Transport checksum** (`--tailscale`/`--rclone` only) - before decryption,
   the downloaded encrypted file's checksum is compared against the remote's
   own hash (`sha256sum` over SSH for Tailscale; the storage backend's native
   hash via `rclone check` for rclone). Catches corruption introduced during
   the download itself.
2. **Structural integrity** (always runs) - `PRAGMA integrity_check` against
   the fully restored `.db` file, confirming it's a well-formed SQLite
   database with no internal corruption.
3. **Byte-for-byte hash match** (always attempted) - `backup.sh` writes a
   `<stamp>.db.sha256` sidecar next to every encrypted backup, at every
   destination, computed from the plaintext snapshot before compression/
   encryption ever touch it. `restore.sh` finds/fetches that sidecar
   automatically and compares it against the restored file's own hash.
   Since compression and encryption are both lossless, these should match
   exactly, every time - this is a strictly stronger guarantee than the
   structural check alone, since it proves the restored file matches what
   was actually backed up, not just that it isn't corrupt.

Backups made before the hash-sidecar feature existed won't have one -
`restore.sh` notices, skips that specific check, and says so explicitly
rather than failing or pretending it ran.

Runs all applicable checks automatically after decryption. **Test restores
periodically** - an untested backup is a hope, not a backup.
