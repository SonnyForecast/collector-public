# Raspberry Pi collector

An always-on Raspberry Pi (64-bit Raspberry Pi OS) runs some of this repo's collectors exactly on time. GitHub Actions
stays the backup, unchanged. What runs when: `jobs.py`. How it works: the header of `pi_collect.py`.

Install or update, as the normal user:

    bash <(curl -fsSL https://raw.githubusercontent.com/SonnyForecast/collector-public/main/pi/setup.sh)

It asks for three tokens and keeps them only on the Pi (`~/hpfc-pi/tokens.env`, readable by that user only). A job
without its token is skipped. The Hugging Face token should be able to write to the Pi's own dataset and nothing else.

| To | Type |
|---|---|
| see if it runs | `systemctl status hpfc-pi` |
| read today's log | `journalctl -u hpfc-pi --since today` |
| stop / start | `sudo systemctl stop hpfc-pi` / `sudo systemctl start hpfc-pi` |
| remove it | `sudo systemctl disable --now hpfc-pi`, then delete `~/hpfc-pi` (check that `~/hpfc-pi/spool` is empty first) |

The Pi takes merged changes of `main` once a night at 03:00. `.github/workflows/pi_health.yml` turns red when the Pi has
not reported for 6 hours.
