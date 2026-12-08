# CYD Wi-Fi scan for jbweb (a "CYD radios" card, for later)

The cydscreen service (cydscreen 0.8, CYD firmware 0.9) runs Wi-Fi scans on the CYD's own radio when asked through
a file, and writes the result to a file. jbweb needs no serial port or protocol code: it only touches one file and
reads another. Both are in the cache directory of the user the service runs as (`pi`):

| File | Who writes it | What |
|---|---|---|
| `~/.cache/cydscreen/scan.request` | jbweb (or the CYD Screen app) | touching it (create, or set its mtime to now) asks for a scan |
| `~/.cache/cydscreen/scan.json` | the service | the last result, replaced atomically (written to `scan.json.tmp`, then renamed) |

`$XDG_CACHE_HOME/cydscreen/` if the service has `XDG_CACHE_HOME` set (it normally doesn't).

## scan.json

```json
{"at": 1764770000, "networks": [
{"bssid": "aa:bb:cc:00:00:02", "rssi": -40, "channel": 1, "auth": "open", "ssid": "cafe"},
{"bssid": "aa:bb:cc:00:00:01", "rssi": -70, "channel": 6, "auth": "WPA2", "ssid": "home"}
]}
```

- `at`: Unix time (s) the file was written.
- `networks`: strongest first. `rssi` in dBm; `channel` 1-14 (5 GHz never: the ESP32 is 2.4 GHz only); `ssid` may be
  empty (a hidden network); `auth` is one of `open`, `WEP`, `WPA`, `WPA2`, `WPA/WPA2`, `WPA2-EAP`, `WPA3`,
  `WPA2/WPA3`, `WAPI`, or a number for a mode the service doesn't name.
- `error` (only when there was no scan): why, e.g. the CYD's firmware is older than 0.9. `networks` is then `[]`.
- It is real JSON (`json.load` it). The service also puts one network per line, which is only for the C app.

## How a card should use it

1. On "Scan": touch `scan.request` (`os.utime(path, None)` after creating it if missing), remember its mtime.
2. Poll `scan.json`'s mtime every 0.5 s; the result is in when `scan.json` is newer than the request. A scan takes
   about 3 s (200 ms per channel). Give up after 8 s and say "no answer": the service isn't running, or the CYD
   isn't linked (the service asks only on a live link: USB, Grove or Wi-Fi), or it is asleep.
3. Show `networks` with the age from `at` ("12 s ago"). Treat a result older than about 60 s as stale (grey it out),
   and never show it as current if `scan.json` is older than the last request.
4. No auto-refresh faster than every 15 s: while the CYD scans, a Wi-Fi link to it pauses (the radio leaves its
   channel), and on a wired link the CYD's Wi-Fi radio is switched on just for the scan.

The scan is read-only: an ordinary active scan (probe requests), no joining, nothing else sent.

BLE scans are not built yet (the CYD's RAM: to be checked once the Wi-Fi link has been measured on the device).

# CYD Wi-Fi monitor for jbweb (a "CYD monitor" card, for later)

The cydscreen service (cydscreen 0.9, CYD firmware 0.10) runs the CYD's radio in monitor mode (listen only, 2.4 GHz)
when asked through a file, writes a pcap, and keeps a live summary in another file. Same directory as above.

| File | Who writes it | What |
|---|---|---|
| `~/.cache/cydscreen/monitor.request` | jbweb (or the CYD Screen app) | JSON: `{"hop": true, "seconds": 60}` or `{"channel": 6, "seconds": 60}`, optional `"full": true` (payloads up to 256 bytes; default headers only). The service takes it (reads and deletes it). While a capture runs, any new request ends it: write `{"stop": true}`. Write it to a `.tmp` and rename it, so the service never reads half of it |
| `~/.cache/cydscreen/monitor.json` | the service | the capture's summary, replaced atomically every 2 s while it runs, and once more at the end; mode 0600 |
| `~/captures/cyd-YYYYmmdd-HHMMSS.pcap` | the service | the frames (radiotap + 802.11), directory 0700, files 0600 |

The service only captures on a cable link (USB or Grove) with firmware 0.10+; otherwise `monitor.json` gets
`"running": false` and an `error`. The CYD's Wi-Fi link drops while it runs; the mirror on the CYD pauses.

## monitor.json

```json
{"at": 1764770000, "running": true, "file": "/home/pi/captures/cyd-20261203-101500.pcap", "ap_count": 2, "client_count": 2, "alert_count": 1, "deauth_count": 12, "frames": 840, "dropped": 3, "channel": 6, "full": false, "seconds": 60.0, "deauth": {"aa:bb:cc:00:00:01": 12}, "channels": {"1": 210, "6": 600, "11": 30}, "rates": {"1": 0.0, "6": 31.5, "11": 2.0}, "alerts": [
"deauth flood: aa:bb:cc:00:00:01 (12 frames)"
], "aps": [
{"bssid": "aa:bb:cc:00:00:01", "ssid": "home", "channel": 6, "rssi": -41, "clients": ["f0:18:98:44:55:66"]},
{"bssid": "12:34:56:00:00:01", "ssid": "cafe", "channel": 11, "rssi": -70, "clients": []}
], "clients": [
{"mac": "dc:a6:32:11:22:33", "bssid": "", "probes": ["home", "work"], "rssi": -60},
{"mac": "f0:18:98:44:55:66", "bssid": "aa:bb:cc:00:00:01", "probes": [], "rssi": -55}
]}
```

- `at`: Unix time (s) of the write. `running`: false once it has ended (or never started: then `error` says why).
  Treat `running: true` with an `at` older than about 10 s as ended (the service stopped mid-capture).
- `file`: the pcap. `frames`: frames received so far; `dropped`: frames the CYD heard but had no room for (busy air,
  slow link). `channel`: the channel it is on now (hopping: changes every 250 ms).
- `aps`: strongest first. `ssid` empty for a hidden network; `channel` from the beacon (else where it was heard);
  `clients`: MACs seen exchanging data with it.
- `clients`: `bssid` the AP it was seen talking to (empty if none), `probes` the network names it asked for,
  `rssi` its last signal (null if only heard as a receiver).
- `deauth`: deauthentication + disassociation frames per BSSID. `channels`: frames per channel so far; `rates`: frames
  per second per channel over the last 2 s (keys are channel numbers as strings).
- `alerts`: text. `deauth flood: <bssid> (n frames)` (more than 10 in 10 s); `evil twin? check: <ssid> from n
  BSSIDs, m vendors` (a hint only: mesh and guest networks do it too).
- Real JSON; the single values are on the first line and each alert, AP and client on a line of its own (the C app
  reads only the first line).

## How a card should use it

Show a Start button (hop 60 s) and Stop; poll `monitor.json` every 2 s while `running`. Show the counts, the alerts
prominently, the AP list, and the pcap name (with a download link if jbweb serves `~/captures`, to the logged-in user
only: the captures are personal data). Never start captures automatically.
