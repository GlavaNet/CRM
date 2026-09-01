# Backups

`scripts/backup.sh` takes a weekly encrypted snapshot of the CRM database following
the 3-2-1 rule: 3 copies, 2 media types, 1 offsite. All copies are encrypted with
[age](https://github.com/FiloSottile/age) before they leave the machine, so nothing
readable ever touches a third-party service.

- Copy 1: the live database (`$CRM_DATA_DIR/glavanet.db`)
- Copy 2: local backup dir + optionally a second disk/mount
- Copy 3: offsite - a remote device you own (via Tailscale), and/or an encrypted
  cloud destination (via rclone, e.g. Backblaze B2 free tier)

## One-time setup

1. Generate a keypair:
   ```
   age-keygen -o ~/.age/backup-key.txt
   chmod 600 ~/.age/backup-key.txt
   ```
2. Store `~/.age/backup-key.txt` somewhere **other than** your backup destinations
   (password manager, printed copy, etc). Losing it makes all backups unreadable -
   there is no recovery.
3. Add the printed public key and your paths to `.env` (see the header comment in
   `scripts/backup.sh` for the full list of variables).
4. If using Tailscale offsite: join both machines to your tailnet, set up SSH key
   auth, and create the remote directory.
5. If using rclone/cloud offsite: run `rclone config` to add your remote.

## Running

Manually:
```
./scripts/backup.sh
```

Weekly via cron:
```
0 2 * * 0 /full/path/to/scripts/backup.sh >> /var/log/glavanet_backup.log 2>&1
```

## Restoring

```
./scripts/restore.sh /path/to/glavanet_YYYYMMDD.db.gz.age [output_path]
```

Runs an integrity check automatically after decryption. **Test this periodically** -
an untested backup is a hope, not a backup.
